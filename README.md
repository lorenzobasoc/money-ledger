# money-ledger

money-ledger is my personal expense service. I use it to keep a record of what I
spend: categories, shared expenses split in half, and exchange rates as of the day
of each expense. It is a small HTTP API used by
[Colf](https://github.com/lorenzobasoc/colf), my personal assistant on Telegram. It
can also import expenses that I write as plain text in Notion.

## What it does

- **HTTP API**: a bearer token protects every endpoint. It listens on
  `127.0.0.1:8001`:
  - `GET /api/categories`: the categories, the shared-expense name and the
    classifier hints from the config;
  - `GET /api/expenses?year=&month=`: the summary of one month;
  - `POST /api/expenses/prepare`: turns proposed expenses into EUR amounts, without
    writing anything;
  - `POST /api/expenses` and `POST /api/expenses/remove`: write or remove expenses.
    A write waits for a file lock and answers `423` if it stays busy.
- **Exchange rates**: amounts in other currencies are converted with the ECB
  reference rate of the expense date, through Frankfurter. If that day has no rate,
  the most recent one within seven days is used. Never a future rate. EUR amounts are
  rounded to the nearest 0.05 EUR.
- **Shared expenses**: a shared expense is split in half. Each half is rounded on its
  own, so both shares are equal.
- **Pluggable storage**: the `[storage]` section of the config chooses the backend.
  Google Sheets is the only one today: one spreadsheet per year, one tab per month,
  and a hidden tab with the import ledger. A new backend implements the store
  protocol in `src/expenses/storage/base.py` and is registered in
  `src/expenses/storage/__init__.py`.
- **Notion import**: a systemd timer runs every 30 minutes. It reads the Notion pages
  I list, where each line is an expense, classifies the new ones with the local
  `claude` CLI on its subscription login, writes them to the ledger and marks each
  line with ✅. A line is an amount at the end, after a day line:

  ```text
  9
  Lunch 12
  Taxi 8 B
  ```

  `B` at the end means a shared expense. A currency property on the page sets the
  currency.

## Running

```bash
uv sync
```

Copy `config/expenses.example.toml` to `config/expenses.toml` (git-ignored) and fill
it in. Put `EXPENSES_TOKEN` and `GOOGLE_SERVICE_ACCOUNT_PATH` in a `.env` file or in
the environment (see `deploy/env.example`), then:

```bash
uv run python -m expenses
```

The installation on a server, the Notion setup and the recovery steps are in
[docs/setup.md](docs/setup.md).

## Tests

```bash
uv run pytest
```

Tests do not touch the network: Notion, Google, Frankfurter and Claude are replaced
by fakes, and the storage by an in-memory store.

---

More features will come over time.
