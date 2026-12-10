"""Use-case logic for the HTTP API: preparing expenses, month summary, the write lock. No HTTP here."""
import fcntl
import os
import re
import time
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .conversion import split_eur
from .domain import Month


@dataclass(frozen=True)
class Proposal:
    day: date
    description: str
    amount: str  # as sent by the client; parsed by prepare()
    currency: str
    shared: bool
    category: str  # key of the categories config


DEFAULT_SYNC_LOCK = "data/notion-sync.lock"


def sync_lock_path() -> Path:
    """Lock file shared by the API writes and the Notion sync: SYNC_LOCK_PATH, else the default."""
    return Path(os.environ.get("SYNC_LOCK_PATH", DEFAULT_SYNC_LOCK)).expanduser()


def money(text: str) -> Decimal:
    """Finite Decimal from a client string; ValueError otherwise."""
    try:
        value = Decimal(text)
    except (InvalidOperation, TypeError):
        raise ValueError("importo non valido") from None
    # copy_abs, not abs: abs() applies the context and raises Overflow on huge exponents.
    if not value.is_finite() or value.copy_abs() >= Decimal("1e9"):
        raise ValueError("importo non valido")
    return value


def money_text(value: Decimal) -> str:
    return f"{value:.2f}"


def prepare(proposals: list[Proposal], today: date, categories: dict[str, str], *,
            rate_getter) -> tuple[list[dict], list[str]]:
    items, errors = [], []
    for p in proposals:
        name = f"{p.description} ({p.day.isoformat()})"
        try:
            amount = money(p.amount)
        except ValueError:
            amount = None
        if not p.description.strip():
            errors.append(f"{name}: descrizione mancante")
        elif p.day > today:
            errors.append(f"{name}: data nel futuro")
        elif amount is None or amount <= 0:
            errors.append(f"{name}: importo non valido")
        elif not re.fullmatch(r"[A-Z]{3}", p.currency):
            errors.append(f"{name}: valuta non valida")
        elif p.category not in categories:
            errors.append(f'{name}: categoria sconosciuta "{p.category}"')
        else:
            try:
                personal, shared_eur = split_eur(amount, rate_getter(p.currency, p.day), p.shared)
            except Exception:
                errors.append(f"{name}: cambio {p.currency}/EUR non disponibile")
                continue
            items.append({"date": p.day.isoformat(), "description": p.description,
                          "category": categories[p.category], "personal_eur": money_text(personal),
                          "shared_eur": money_text(shared_eur), "shared": p.shared,
                          "amount": money_text(amount), "currency": p.currency})
    return items, errors


def month_summary(data: Month) -> dict:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for r in data.rows:
        totals[r.category] += r.eur
    return {
        "rows": [{"day": r.day.day, "description": r.description, "category": r.category,
                  "eur": money_text(r.eur)} for r in data.rows],
        "totals": {k: money_text(v) for k, v in totals.items()},
        "total": money_text(sum(totals.values(), Decimal("0"))),
        "shared": [{"day": s.day.day, "description": s.description, "eur": money_text(s.eur)}
                   for s in data.shared],
        "shared_total": money_text(sum((s.eur for s in data.shared), Decimal("0"))),
    }


@contextmanager
def write_lock(path: Path, timeout: float = 60):
    """Exclusive flock on the sync lock file, shared with the Notion sync. TimeoutError when busy."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with open(path, "a+") as fd:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Sync Notion in corso, riprova tra poco") from None
                time.sleep(0.1)
        yield
