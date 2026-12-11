"""Anti-duplicate journal of what the sources have shown."""
from contextlib import AbstractContextManager
import json
import os
from pathlib import Path
import sqlite3
import uuid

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
                             'prepared': None, 'block': expense.ref, 'marked': int(expense.checked)}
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
