from datetime import date
from typing import Protocol

from ..domain import Entry, Expense, Month


class ExpenseStore(Protocol):
    def month(self, year: int, month: int) -> Month: ...
    def add(self, expenses: list[Expense]) -> None: ...
    def remove(self, expenses: list[Expense]) -> None: ...  # ValueError se non trovata, senza toccare nulla
    def recent(self, until: date, limit: int) -> list[Entry]: ...  # più vecchie prima
    def imports(self) -> dict[str, dict]: ...  # tutti gli anni
    def add_imports(self, records: list[dict]) -> None: ...  # spese + registro insieme
