"""Imports expenses from the sources into the expense store. Run: python -m expenses.importer.run [--dry-run]."""
import argparse
from contextlib import ExitStack
from datetime import date, datetime
import json
import logging
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from .. import config
from ..config import Config
from ..conversion import get_rate, split_eur
from ..http import json_client
from ..service import money_text, sync_lock_path, write_lock
from ..storage import build_store
from .classify import classify
from .journal import CONTINUITY_ERROR, Journal, check_continuity
from .sources.notion import Notion, NotionSource

logger = logging.getLogger(__name__)


def claude_classifier(cfg: Config, binary: str):
    """Classifier for import_source: the store's examples carry labels, Claude gets the category keys."""
    keys = {label: key for key, label in cfg.categories.items()}
    def classifier(expenses, examples):
        sent = [{'description': e.description, 'category': keys[e.category]} for e in examples]
        return classify(expenses, sent, cfg.categories, cfg.hints, binary=binary)
    return classifier


def import_source(source, journal, store, today, *, dry_run=False,
                  classifier, rate_getter=get_rate):
    bound = journal.bind(source.key, source.fetch(today), today)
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
            record = {'id': entry['id'], 'page': source.key, 'source': expense.source_id,
                'date': day.isoformat(), 'description': expense.description,
                'amount': str(expense.amount), 'currency': expense.currency,
                'shared': expense.shared, 'category': categories[expense.source_id],
                'personal_eur': money_text(personal), 'shared_eur': money_text(shared_eur),
                'rate': str(rate.eur_per_unit), 'rate_date': rate.effective_date.isoformat()}
            journal.prepared(entry['id'], record)
        prepared.append(record)
        tick.append(expense)
    if dry_run:
        return prepared
    if prepared:
        store.add_imports(prepared)
    # A failed tick is recovered from the expense store on the next run.
    source.mark_imported(tick)
    journal.mark(entry['id'] for expense, entry in bound if expense in tick or expense.checked)
    logger.info('Fonte %s: %d spese importate; %d tick da confermare', source.key, len(prepared), len(tick))
    return prepared


def alert_failure(flag: Path, reason: str, *, client=json_client):
    """Telegram message on the first failed run only; a successful run removes the flag."""
    token, chat = os.environ.get('TELEGRAM_BOT_TOKEN'), os.environ.get('TELEGRAM_CHAT_ID')
    if not token or not chat or flag.exists():
        return
    try:
        client(f'https://api.telegram.org/bot{token}')('POST', '/sendMessage', {
            'chat_id': chat, 'text': f'⚠️ Importazione spese ferma:\n{reason}'})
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
    sources = [NotionSource(notion, page) for page in pages]
    today = datetime.now(ZoneInfo(os.environ['SYNC_TIMEZONE'])).date()
    classifier = claude_classifier(cfg, os.environ.get('CLAUDE_BIN', 'claude'))
    with Journal(state_path, dry_run=dry_run) as journal:
        # Check the whole store before binding current rows: a lost journal must not re-import old months.
        check_continuity(journal, store)
        for source in sources:
            preview = import_source(source, journal, store, today, dry_run=dry_run, classifier=classifier)
            if dry_run:
                print(json.dumps(preview, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description='Importa nel registro spese quelle delle fonti esterne')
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
