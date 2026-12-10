from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class Expense:
    day: date
    description: str
    category: str  # etichetta salvata
    personal_eur: Decimal
    shared_eur: Decimal
    shared: bool


@dataclass(frozen=True)
class Entry:
    day: date
    description: str
    category: str  # "" per le quote condivise
    eur: Decimal


@dataclass(frozen=True)
class Month:
    rows: list[Entry]
    shared: list[Entry]
