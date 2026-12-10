"""HTTP API: bearer auth, endpoints, and error mapping (422 invalid data, 423 lock busy, 502 store failure)."""
import datetime
import logging
import re
import secrets
from decimal import Decimal
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .config import Config
from .conversion import get_rate
from .domain import Expense
from .service import Proposal, money, money_text, month_summary, prepare, write_lock
from .storage.base import ExpenseStore

CENT = Decimal("0.01")


class ProposalIn(BaseModel):
    date: datetime.date
    description: str
    amount: str
    currency: str
    shared: bool
    category: str  # key


class PrepareIn(BaseModel):
    today: datetime.date
    expenses: list[ProposalIn]


class ItemIn(BaseModel):
    date: datetime.date
    description: str
    category: str  # label
    personal_eur: str
    shared_eur: str
    shared: bool
    amount: str
    currency: str


class ExpensesIn(BaseModel):
    expenses: list[ItemIn]


def _storage_error(error: Exception) -> HTTPException:
    logging.exception("errore dello storage")
    return HTTPException(502, str(error) or "Errore dello storage")


def _item(raw: ItemIn, labels: set[str]) -> tuple[Expense, dict]:
    """Validates one written item; returns the store record and the JSON echo. HTTPException 422 otherwise."""
    if not raw.description.strip():
        raise HTTPException(422, "descrizione mancante")
    try:
        amount, personal, shared_eur = money(raw.amount), money(raw.personal_eur), money(raw.shared_eur)
    except ValueError:
        raise HTTPException(422, f"{raw.description}: importo non valido") from None
    name = f"{raw.description} ({raw.date.isoformat()})"
    if personal != personal.quantize(CENT) or shared_eur != shared_eur.quantize(CENT):
        raise HTTPException(422, f"{name}: importo con più di due decimali")
    if raw.category not in labels:
        raise HTTPException(422, f'{name}: categoria sconosciuta "{raw.category}"')
    if amount <= 0 or personal < 0 or shared_eur < 0:
        raise HTTPException(422, f"{name}: importo non valido")
    if not raw.shared and shared_eur > 0:
        raise HTTPException(422, f"{name}: quota condivisa su una spesa non condivisa")
    if not re.fullmatch(r"[A-Z]{3}", raw.currency):
        raise HTTPException(422, f"{name}: valuta non valida")
    expense = Expense(raw.date, raw.description, raw.category, personal, shared_eur, raw.shared)
    echo = {"date": raw.date.isoformat(), "description": raw.description, "category": raw.category,
            "personal_eur": money_text(personal), "shared_eur": money_text(shared_eur),
            "shared": raw.shared, "amount": money_text(amount), "currency": raw.currency}
    return expense, echo


def create_app(cfg: Config, store: ExpenseStore, token: str, lock_path: Path,
               rate_getter=get_rate, lock_timeout: float = 15) -> FastAPI:
    labels = set(cfg.categories.values())

    def require_token(authorization: str | None = Header(default=None)) -> None:
        scheme, _, given = (authorization or "").partition(" ")
        if scheme != "Bearer" or not secrets.compare_digest(given.encode(), token.encode()):
            raise HTTPException(401, "Token mancante o non valido", headers={"WWW-Authenticate": "Bearer"})

    app = FastAPI(dependencies=[Depends(require_token)], docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc: RequestValidationError):
        detail = "; ".join(f"{'.'.join(str(p) for p in e['loc'][1:])}: {e['msg']}" for e in exc.errors())
        return JSONResponse({"detail": detail}, status_code=422)

    def write(action, expenses: list[Expense]) -> None:
        def run():
            try:
                action(expenses)
            except Exception as error:
                raise _storage_error(error) from None
        try:
            with write_lock(lock_path, lock_timeout):
                run()
        except TimeoutError as error:  # before OSError: TimeoutError is a subclass
            raise HTTPException(423, str(error)) from None
        except OSError as error:  # lock file unusable
            raise _storage_error(error) from None

    @app.get("/api/categories")
    def categories():
        return {"categories": cfg.categories, "shared_with": cfg.shared_with, "hints": cfg.hints}

    @app.get("/api/expenses")
    def expenses(year: int = Query(ge=1, le=9999), month: int = Query(ge=1, le=12)):
        try:
            data = store.month(year, month)
        except Exception as error:
            raise _storage_error(error) from None
        return month_summary(data)

    @app.post("/api/expenses/prepare")
    def prepare_expenses(body: PrepareIn):
        proposals = [Proposal(p.date, p.description, p.amount, p.currency, p.shared, p.category)
                     for p in body.expenses]
        items, errors = prepare(proposals, body.today, cfg.categories, rate_getter=rate_getter)
        return {"prepared": items, "errors": errors}

    @app.post("/api/expenses")
    def save_expenses(body: ExpensesIn):
        checked = [_item(raw, labels) for raw in body.expenses]
        write(store.add, [expense for expense, _ in checked])
        return {"saved": [echo for _, echo in checked]}

    @app.post("/api/expenses/remove")
    def remove_expenses(body: ExpensesIn):
        checked = [_item(raw, labels) for raw in body.expenses]
        write(store.remove, [expense for expense, _ in checked])
        return {"removed": len(checked)}

    return app
