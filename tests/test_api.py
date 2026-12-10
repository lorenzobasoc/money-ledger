import fcntl
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from expenses.api import create_app
from expenses.config import Config
from expenses.conversion import Rate
from expenses.storage.memory import MemoryStore

TOKEN = "test-token"
CATEGORIES = {"Food": "Food label", "Other": "Other label"}
MISSING_RATE_DAY = date(2026, 3, 9)
SHORT_ITEM_FIELDS = {"date", "description", "category", "personal_eur", "shared_eur", "shared", "amount", "currency"}


def rate(currency, day):
    if currency == "USD" and day == MISSING_RATE_DAY:
        raise ValueError("no rate")
    return Rate(currency, day, day, Decimal("1") if currency == "EUR" else Decimal("0.5"))


def proposal(**overrides):
    base = {"date": "2026-03-08", "description": "pizza", "amount": "20", "currency": "USD",
            "shared": False, "category": "Food"}
    return {**base, **overrides}


@pytest.fixture
def lock_path(tmp_path):
    return tmp_path / "sync.lock"


@pytest.fixture
def client(lock_path):
    cfg = Config(CATEGORIES, "Alex", "Supermarket: Food.", {})
    return TestClient(create_app(cfg, MemoryStore(), TOKEN, lock_path, rate_getter=rate, lock_timeout=0.2))


@pytest.fixture
def auth():
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def item():
    return {"date": "2026-03-05", "description": "pizza", "category": "Food label",
            "personal_eur": "5.00", "shared_eur": "5.00", "shared": True,
            "amount": "10.00", "currency": "EUR"}


def test_requires_token(client):
    assert client.get("/api/categories", headers={"Authorization": "Bearer no"}).status_code == 401


def test_missing_token_is_401(client):
    r = client.get("/api/categories")
    assert r.status_code == 401 and isinstance(r.json()["detail"], str)


def test_categories(client, auth):
    r = client.get("/api/categories", headers=auth)
    assert r.status_code == 200
    assert r.json() == {"categories": CATEGORIES, "shared_with": "Alex", "hints": "Supermarket: Food."}


def test_prepare_converts_and_rounds(client, auth):
    r = client.post("/api/expenses/prepare", json={"today": "2026-03-10", "expenses": [proposal()]}, headers=auth)
    assert r.status_code == 200 and r.json()["errors"] == []
    (got,) = r.json()["prepared"]
    assert set(got) == SHORT_ITEM_FIELDS
    assert got == {"date": "2026-03-08", "description": "pizza", "category": "Food label",
                   "personal_eur": "10.00", "shared_eur": "0.00", "shared": False,
                   "amount": "20.00", "currency": "USD"}


def test_prepare_shared_splits_half(client, auth):
    body = {"today": "2026-03-10", "expenses": [proposal(amount="10", currency="EUR", shared=True)]}
    (got,) = client.post("/api/expenses/prepare", json=body, headers=auth).json()["prepared"]
    assert got["personal_eur"] == "5.00" and got["shared_eur"] == "5.00" and got["shared"] is True


def test_prepare_rejects_future_and_unknown_category(client, auth):
    bad = [proposal(date="2026-03-11"), proposal(category="Boh"), proposal(amount="0"),
           proposal(currency="usd"), proposal(amount="-3"), proposal(amount="NaN")]
    r = client.post("/api/expenses/prepare", json={"today": "2026-03-10", "expenses": bad}, headers=auth)
    assert r.status_code == 200
    assert r.json()["prepared"] == [] and len(r.json()["errors"]) == 6


def test_prepare_rate_failure_drops_only_that_expense(client, auth):
    body = {"today": "2026-03-10", "expenses": [proposal(date="2026-03-09"), proposal(amount="4", currency="EUR")]}
    r = client.post("/api/expenses/prepare", json=body, headers=auth).json()
    assert len(r["prepared"]) == 1 and r["prepared"][0]["currency"] == "EUR"
    assert len(r["errors"]) == 1 and "cambio USD/EUR non disponibile" in r["errors"][0]


def test_save_echoes_items_with_two_decimals(client, auth, item):
    r = client.post("/api/expenses", json={"expenses": [{**item, "personal_eur": "5"}]}, headers=auth)
    assert r.status_code == 200
    assert r.json()["saved"] == [{**item, "personal_eur": "5.00"}]


def test_save_then_month_totals_and_remove(client, auth, item):
    bus = {**item, "description": "bus", "category": "Other label", "personal_eur": "2.00",
           "shared_eur": "0.00", "shared": False, "amount": "2.00"}
    assert client.post("/api/expenses", json={"expenses": [item, bus]}, headers=auth).status_code == 200

    month = client.get("/api/expenses?year=2026&month=3", headers=auth).json()
    assert month["rows"] == [
        {"day": 5, "description": "pizza", "category": "Food label", "eur": "5.00"},
        {"day": 5, "description": "bus", "category": "Other label", "eur": "2.00"}]
    assert month["totals"] == {"Food label": "5.00", "Other label": "2.00"}
    assert month["total"] == "7.00"
    assert month["shared"] == [{"day": 5, "description": "pizza", "eur": "5.00"}]
    assert month["shared_total"] == "5.00"

    empty = client.get("/api/expenses?year=2026&month=4", headers=auth).json()
    assert empty == {"rows": [], "totals": {}, "total": "0.00", "shared": [], "shared_total": "0.00"}

    r = client.post("/api/expenses/remove", json={"expenses": [item]}, headers=auth)
    assert r.status_code == 200 and r.json() == {"removed": 1}
    assert len(client.get("/api/expenses?year=2026&month=3", headers=auth).json()["rows"]) == 1


def test_remove_missing_expense_changes_nothing(client, auth, item):
    client.post("/api/expenses", json={"expenses": [item]}, headers=auth)
    r = client.post("/api/expenses/remove", json={"expenses": [item, {**item, "description": "edited"}]}, headers=auth)
    assert r.status_code == 502 and "edited" in r.json()["detail"]
    assert len(client.get("/api/expenses?year=2026&month=3", headers=auth).json()["rows"]) == 1


def test_busy_lock_writes_nothing(client, auth, item, lock_path):   # app con lock_timeout=0.2
    with open(lock_path, "w") as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert client.post("/api/expenses", json={"expenses": [item]}, headers=auth).status_code == 423
    assert client.get("/api/expenses?year=2026&month=3", headers=auth).json()["rows"] == []


@pytest.mark.parametrize("field, value", [
    ("amount", "NaN"), ("amount", "Infinity"), ("amount", "-1"), ("amount", "0"),
    ("personal_eur", "-0.05"), ("shared_eur", "inf"), ("personal_eur", "abc")])
@pytest.mark.parametrize("path", ["/api/expenses", "/api/expenses/remove"])
def test_invalid_money_is_422_and_writes_nothing(client, auth, item, path, field, value):
    r = client.post(path, json={"expenses": [item, {**item, field: value}]}, headers=auth)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    assert client.get("/api/expenses?year=2026&month=3", headers=auth).json()["rows"] == []


def test_unknown_category_label_is_422(client, auth, item):
    r = client.post("/api/expenses", json={"expenses": [{**item, "category": "Food"}]}, headers=auth)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)


def test_malformed_input_is_422_with_string_detail(client, auth):
    r = client.post("/api/expenses/prepare", json={"today": "2026-02-30", "expenses": []}, headers=auth)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    r = client.get("/api/expenses?year=2026&month=13", headers=auth)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    r = client.get("/api/expenses?year=abc&month=3", headers=auth)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)


def test_store_failure_is_502(lock_path, auth, item):
    class Broken(MemoryStore):
        def add(self, expenses):
            raise RuntimeError("sheets down")

    cfg = Config(CATEGORIES, "Alex", "", {})
    client = TestClient(create_app(cfg, Broken(), TOKEN, lock_path, rate_getter=rate))
    r = client.post("/api/expenses", json={"expenses": [item]}, headers=auth)
    assert r.status_code == 502 and "sheets down" in r.json()["detail"]


def test_blank_description_is_rejected_on_write_and_prepare(client, auth, item):
    blank = {**item, "description": "   "}
    r = client.post("/api/expenses", json={"expenses": [blank]}, headers=auth)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    assert client.get("/api/expenses?year=2026&month=3", headers=auth).json()["rows"] == []
    body = {"today": "2026-03-10", "expenses": [proposal(description="  ")]}
    r = client.post("/api/expenses/prepare", json=body, headers=auth).json()
    assert r["prepared"] == [] and "descrizione mancante" in r["errors"][0]


@pytest.mark.parametrize("field", ["personal_eur", "shared_eur"])
def test_more_than_two_decimals_is_422(client, auth, item, field):
    r = client.post("/api/expenses", json={"expenses": [{**item, field: "1.234"}]}, headers=auth)
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    r = client.post("/api/expenses/remove", json={"expenses": [{**item, field: "1.234"}]}, headers=auth)
    assert r.status_code == 422
    assert client.get("/api/expenses?year=2026&month=3", headers=auth).json()["rows"] == []


def test_amount_of_one_billion_or_more_is_rejected(client, auth, item):
    for field in ("amount", "personal_eur"):
        for huge in ("1000000000", "1e1000000"):
            r = client.post("/api/expenses", json={"expenses": [{**item, field: huge}]}, headers=auth)
            assert r.status_code == 422
    body = {"today": "2026-03-10", "expenses": [proposal(amount="1e9"), proposal(amount="1e1000000")]}
    r = client.post("/api/expenses/prepare", json=body, headers=auth).json()
    assert r["prepared"] == [] and len(r["errors"]) == 2 and "importo non valido" in r["errors"][0]


def test_shared_amount_on_unshared_expense_is_422(client, auth, item):
    bad = {**item, "shared": False, "shared_eur": "5.00"}
    assert client.post("/api/expenses", json={"expenses": [bad]}, headers=auth).status_code == 422
    assert client.post("/api/expenses/remove", json={"expenses": [bad]}, headers=auth).status_code == 422
    assert client.get("/api/expenses?year=2026&month=3", headers=auth).json()["rows"] == []


def test_lock_file_os_error_is_502(tmp_path, auth, item):
    cfg = Config(CATEGORIES, "Alex", "", {})
    # A directory cannot be opened as the lock file: OSError from write_lock.
    client = TestClient(create_app(cfg, MemoryStore(), TOKEN, tmp_path, rate_getter=rate))
    r = client.post("/api/expenses", json={"expenses": [item]}, headers=auth)
    assert r.status_code == 502 and isinstance(r.json()["detail"], str)


def test_storage_error_without_message_gets_default_detail(lock_path, auth, item, caplog):
    class Silent(MemoryStore):
        def add(self, expenses):
            raise RuntimeError("")

    cfg = Config(CATEGORIES, "Alex", "", {})
    client = TestClient(create_app(cfg, Silent(), TOKEN, lock_path, rate_getter=rate))
    r = client.post("/api/expenses", json={"expenses": [item]}, headers=auth)
    assert r.status_code == 502 and r.json() == {"detail": "Errore dello storage"}
    assert any(rec.exc_info for rec in caplog.records)
