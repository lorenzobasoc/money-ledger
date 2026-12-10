"""In-memory store with the same rules as the sheet store; for tests."""
from datetime import date
from decimal import Decimal

from ..domain import Entry, Expense, Month


def _expense(record: dict) -> Expense:
    return Expense(date.fromisoformat(record['date']), record['description'], record['category'],
                   Decimal(str(record['personal_eur'])), Decimal(str(record['shared_eur'])), record['shared'])


class MemoryStore:
    def __init__(self):
        self._expenses: list[Expense] = []
        self._imports: dict[str, dict] = {}

    def month(self, year: int, month: int) -> Month:
        in_month = [e for e in self._expenses if (e.day.year, e.day.month) == (year, month)]
        return Month(
            rows=[Entry(e.day, e.description, e.category, e.personal_eur) for e in in_month],
            shared=[Entry(e.day, e.description, "", e.shared_eur) for e in in_month if e.shared])

    def add(self, expenses: list[Expense]) -> None:
        self._expenses.extend(expenses)

    def remove(self, expenses: list[Expense]) -> None:
        remaining = list(self._expenses)
        for e in expenses:
            index = next((i for i in range(len(remaining) - 1, -1, -1) if remaining[i] == e), None)
            if index is None:
                raise ValueError(f"Riga non trovata: {e.description}")
            del remaining[index]
        self._expenses = remaining

    def recent(self, until: date, limit: int) -> list[Entry]:
        rows = sorted((e for e in self._expenses if (e.day.year, e.day.month) <= (until.year, until.month)),
                      key=lambda e: e.day)
        return [Entry(e.day, e.description, e.category, e.personal_eur)
                for e in rows[max(0, len(rows) - limit):]]

    def imports(self) -> dict[str, dict]:
        return dict(self._imports)

    def add_imports(self, records: list[dict]) -> None:
        if any(r['id'] in self._imports for r in records):
            raise ValueError('Importazione già registrata; rileggere registro prima di riprovare')
        self._expenses.extend(_expense(r) for r in records)
        self._imports.update({r['id']: r for r in records})
