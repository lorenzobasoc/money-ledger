"""Expense storage backends, chosen by the `[storage]` section of the config."""
import os
from collections.abc import Callable

import gspread

from ..config import Config
from .base import ExpenseStore
from .google_sheets import GoogleSheetsStore


def _google_sheets(cfg: Config) -> ExpenseStore:
    section = cfg.storage.get("google-sheets", {})
    env = section.get("credentials_env", "")
    path = os.environ.get(env) if env else None
    if not path:
        raise ValueError(f"Variabile d'ambiente mancante con le credenziali Google: {env!r}")
    client = gspread.service_account(filename=path)
    return GoogleSheetsStore(client.open_by_key, section.get("spreadsheets", {}), cfg.categories)


BACKENDS: dict[str, Callable[[Config], ExpenseStore]] = {"google-sheets": _google_sheets}


def build_store(cfg: Config) -> ExpenseStore:
    name = cfg.storage.get("backend")
    if name not in BACKENDS:
        raise ValueError(f"Backend di storage sconosciuto: {name}")
    return BACKENDS[name](cfg)
