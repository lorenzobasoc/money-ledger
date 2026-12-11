from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class SourceExpense:
    source_id: str  # identità stabile tra due letture
    ref: str  # posizione nella fonte
    description: str
    amount: Decimal
    currency: str
    shared: bool
    checked: bool  # già gestita nella fonte

    def expense_date(self, today: date) -> date:
        raise NotImplementedError


class Source(Protocol):
    key: str  # unico tra tutte le fonti
    def fetch(self, today: date) -> list[SourceExpense]: ...
    def mark_imported(self, expenses: list[SourceExpense]) -> None: ...
