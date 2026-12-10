"""Imports Notion text expenses into the expense store. Run: python -m expenses.notion_sync.run [--dry-run]."""
import argparse
from contextlib import AbstractContextManager, ExitStack
from datetime import date, datetime
import json
import logging
import os
from pathlib import Path
import sqlite3
import uuid
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from .. import config
from ..config import Config
from ..conversion import get_rate, split_eur
from ..http import json_client
from ..service import sync_lock_path, write_lock
from ..storage import build_store
from .claude import classify
from .model import parse_page
from .notion import Notion

logger = logging.getLogger(__name__)
CONTINUITY_ERROR = 'Continuità journal persa: ripristinare il database locale dal backup'


class Journal(AbstractContextManager):
    """Persist first observation/date and prepared values before any remote writes."""
    def __init__(self, path, *, dry_run=False):
        path = Path(path)
        if dry_run:
            self.db = sqlite3.connect(':memory:')
            if path.exists():
                with sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True) as source:
                    source.backup(self.db)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(path)
            os.chmod(path, 0o600)
        self.db.row_factory = sqlite3.Row
        self.db.execute('''CREATE TABLE IF NOT EXISTS observed (
            id TEXT PRIMARY KEY, page TEXT NOT NULL, source TEXT NOT NULL,
            date TEXT NOT NULL, ignored INTEGER NOT NULL, active INTEGER NOT NULL,
            prepared TEXT, block TEXT NOT NULL, marked INTEGER NOT NULL)''')
        self.db.commit()

    def __exit__(self, *args):
        self.db.close()

    def bind(self, page, expenses, today):
        active = {row['source']: dict(row) for row in self.db.execute(
            'SELECT * FROM observed WHERE page=? AND active=1', (page,))}
        result = []
        with self.db:
            self.db.execute('UPDATE observed SET active=0 WHERE page=?', (page,))
            for expense in expenses:
                entry = active.get(expense.source_id)
                if entry is None:
                    day = today if expense.checked else expense.expense_date(today)
                    entry = {'id': uuid.uuid4().hex, 'page': page, 'source': expense.source_id,
                             'date': day.isoformat(), 'ignored': int(expense.checked), 'active': 1,
                             'prepared': None, 'block': expense.block_id, 'marked': int(expense.checked)}
                    self.db.execute('INSERT INTO observed VALUES (:id,:page,:source,:date,:ignored,:active,:prepared,:block,:marked)', entry)
                else:
                    self.db.execute('UPDATE observed SET active=1 WHERE id=?', (entry['id'],))
                result.append((expense, entry))
        return result

    def ids(self):
        return {row[0] for row in self.db.execute('SELECT id FROM observed')}

    def mark(self, identifiers):
        with self.db:
            self.db.executemany('UPDATE observed SET marked=1 WHERE id=?', [(i,) for i in identifiers])

    def prepared(self, identifier, record):
        with self.db:
            self.db.execute('UPDATE observed SET prepared=? WHERE id=?',
                            (json.dumps(record, ensure_ascii=False), identifier))


def check_continuity(journal, store):
    if set(store.imports()) - journal.ids():
        raise ValueError(CONTINUITY_ERROR)


def claude_classifier(cfg: Config, binary: str):
    """Classifier for sync_page: the store's examples carry labels, Claude gets the category keys."""
    keys = {label: key for key, label in cfg.categories.items()}
    def classifier(expenses, examples):
        sent = [{'description': e.description, 'category': keys[e.category]} for e in examples]
        return classify(expenses, sent, cfg.categories, cfg.hints, binary=binary)
    return classifier


def sync_page(page_id, notion, journal, store, today, *, dry_run=False,
              classifier, rate_getter=get_rate):
    currency = notion.read_currency(page_id)
    expenses = parse_page(page_id, notion.read_page(page_id), today=today, currency=currency)
    bound = journal.bind(page_id, expenses, today)
    known = store.imports()
    if set(known) - journal.ids():
        raise ValueError(CONTINUITY_ERROR)
    pending, tick = [], []
    for expense, entry in bound:
        if entry['ignored']:
            continue
        if entry['id'] in known:
            if entry['prepared'] and known[entry['id']] != json.loads(entry['prepared']):
                raise ValueError('Registro importazioni e journal locale discordanti')
            if not expense.checked:
                tick.append(expense)
        elif expense.checked:
            # Manual ticks are accepted as already dealt with; never import them.
            continue
        else:
            pending.append((expense, entry))
    fresh = [expense for expense, entry in pending if not entry['prepared']]
    categories = classifier(fresh, store.recent(today, 15)) if fresh else {}
    rates = {}
    prepared = []
    for expense, entry in pending:
        if entry['prepared']:
            record = json.loads(entry['prepared'])
        else:
            day = date.fromisoformat(entry['date'])
            key = expense.currency, day
            if key not in rates:
                rates[key] = rate_getter(*key)
            rate = rates[key]
            personal, shared_eur = split_eur(expense.amount, rate, expense.shared)
            record = {'id': entry['id'], 'page': page_id, 'source': expense.source_id,
                'date': day.isoformat(), 'description': expense.description,
                'amount': str(expense.amount), 'currency': expense.currency,
                'shared': expense.shared, 'category': categories[expense.source_id],
                'personal_eur': f'{personal:.2f}', 'shared_eur': f'{shared_eur:.2f}',
                'rate': str(rate.eur_per_unit), 'rate_date': rate.effective_date.isoformat()}
            journal.prepared(entry['id'], record)
        prepared.append(record)
        tick.append(expense)
    if dry_run:
        return prepared
    if prepared:
        store.add_imports(prepared)
    # A failed tick is recovered from the expense store on the next run.
    notion.mark_imported(tick)
    journal.mark(entry['id'] for expense, entry in bound if expense in tick or expense.checked)
    logger.info('Pagina %s: %d spese importate; %d tick da confermare', page_id, len(prepared), len(tick))
    return prepared


def alert_failure(flag: Path, reason: str, *, client=json_client):
    """Telegram message on the first failed run only; a successful run removes the flag."""
    token, chat = os.environ.get('TELEGRAM_BOT_TOKEN'), os.environ.get('TELEGRAM_CHAT_ID')
    if not token or not chat or flag.exists():
        return
    try:
        client(f'https://api.telegram.org/bot{token}')('POST', '/sendMessage', {
            'chat_id': chat, 'text': f'⚠️ Importazione spese da Notion ferma:\n{reason}'})
        flag.touch()
    except Exception as error:
        # The URL carries the bot token: log the error type only.
        logger.error('Avviso Telegram non inviato (%s)', type(error).__name__)


def _sync(dry_run: bool, state_path: Path) -> None:
    cfg = config.load()
    store = build_store(cfg)
    notion = Notion.from_token(os.environ['NOTION_TOKEN'])
    pages = [p.strip() for p in os.environ['NOTION_PAGE_IDS'].split(',') if p.strip()]
    if not pages:
        raise ValueError('NOTION_PAGE_IDS vuoto')
    today = datetime.now(ZoneInfo(os.environ['SYNC_TIMEZONE'])).date()
    classifier = claude_classifier(cfg, os.environ.get('CLAUDE_BIN', 'claude'))
    with Journal(state_path, dry_run=dry_run) as journal:
        # Check the whole store before binding current rows: a lost journal must not re-import old months.
        check_continuity(journal, store)
        for page in pages:
            preview = sync_page(page, notion, journal, store, today, dry_run=dry_run, classifier=classifier)
            if dry_run:
                print(json.dumps(preview, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description='Importa spese testuali Notion nel registro spese')
    parser.add_argument('--dry-run', action='store_true', help='Anteprima senza scritture remote o journal persistente')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    load_dotenv()
    state_path = Path(os.environ.get('SYNC_STATE_PATH', 'data/notion-sync.db')).expanduser()
    lock_path = sync_lock_path()
    failed_flag = lock_path.with_suffix('.failed')
    try:
        with ExitStack() as stack:
            try:
                # Same lock as the API writes; timeout 0 makes the sync skip instead of waiting.
                stack.enter_context(write_lock(lock_path, timeout=0))
            except TimeoutError:
                logger.info('Importazione già in corso; controllo saltato')
                return 0
            _sync(args.dry_run, state_path)
    except Exception as error:
        # Never log tokens or raw HTTP response bodies / Claude prompts.
        logger.error('Importazione sospesa (%s): %s', type(error).__name__, error)
        if not args.dry_run:
            alert_failure(failed_flag, str(error))
        return 1
    if not args.dry_run:
        failed_flag.unlink(missing_ok=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
