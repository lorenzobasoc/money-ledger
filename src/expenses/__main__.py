"""Runs the expenses API on 127.0.0.1:8001. Needs EXPENSES_TOKEN (also read from .env)."""
import os
import sys

import uvicorn
from dotenv import load_dotenv

from . import config
from .api import create_app
from .service import sync_lock_path
from .storage import build_store


def main() -> None:
    load_dotenv()
    token = os.environ.get("EXPENSES_TOKEN", "")
    if not token:
        sys.exit("EXPENSES_TOKEN non impostato: serve il token delle richieste API")
    cfg = config.load()
    lock_path = sync_lock_path()
    app = create_app(cfg, build_store(cfg), token, lock_path)
    uvicorn.run(app, host="127.0.0.1", port=8001)


if __name__ == "__main__":
    main()
