from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from expenses.config import Config
from expenses.domain import Expense, Month
from expenses.storage import build_store
from expenses.storage.memory import MemoryStore

E = Expense(date(2026, 3, 5), "pizza", "Food label", Decimal("5.00"), Decimal("5.00"), True)


def test_add_month_remove():
    s = MemoryStore(); s.add([E])
    m = s.month(2026, 3)
    assert [(r.description, r.eur) for r in m.rows] == [("pizza", Decimal("5.00"))]
    assert [r.eur for r in m.shared] == [Decimal("5.00")]
    s.remove([E])
    assert s.month(2026, 3) == Month([], [])


def test_remove_is_all_or_nothing():
    s = MemoryStore(); s.add([E])
    with pytest.raises(ValueError):
        s.remove([E, replace(E, description="missing")])
    assert len(s.month(2026, 3).rows) == 1


def test_unknown_backend_is_named():
    with pytest.raises(ValueError, match="nope"):
        build_store(Config({"Food": "x"}, "", "", {"backend": "nope"}))


def test_recent_takes_latest_up_to_month_oldest_first():
    s = MemoryStore()
    s.add([replace(E, day=date(2026, 2, 1), description="feb"),
           replace(E, day=date(2026, 3, 1), description="mar"),
           replace(E, day=date(2026, 4, 1), description="april, after until")])
    assert [r.description for r in s.recent(date(2026, 3, 20), 5)] == ["feb", "mar"]
    assert [r.description for r in s.recent(date(2026, 3, 20), 1)] == ["mar"]
    assert [r.category for r in s.recent(date(2026, 3, 20), 1)] == ["Food label"]


def test_imports_round_trip_and_duplicates_are_refused():
    s = MemoryStore()
    record = {"id": "r1", "date": "2026-03-05", "description": "pizza", "category": "Food label",
              "personal_eur": "5.00", "shared_eur": "5.00", "shared": True, "currency": "USD"}
    s.add_imports([record])
    assert s.imports() == {"r1": record}
    assert [r.description for r in s.month(2026, 3).rows] == ["pizza"]
    with pytest.raises(ValueError, match="già registrata"):
        s.add_imports([record])
    assert len(s.month(2026, 3).rows) == 1
