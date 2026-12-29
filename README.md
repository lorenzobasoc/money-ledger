# money-ledger

money-ledger is my personal expense service. I use it to keep a record of what I
spend: categories, shared expenses split in half, and exchange rates as of the day
of each expense. It is a small HTTP API used by
[Colf](https://github.com/lorenzobasoc/colf), my personal assistant on Telegram. It
can also import expenses that I write as plain text in Notion.

## What it does

- **Expenses**: adds, removes and summarises what I spend, month by month.
- **Currencies**: converts everything to EUR with the rate of the day.
- **Shared expenses**: splits them in half and keeps track of the other share.
- **Pluggable storage**: where the data lives is a config choice. Google Sheets
  today, something else tomorrow.
- **Import**: periodically picks up expenses from external sources. Notion today.

It is a small local HTTP API: whatever talks to it, like my assistant, never
needs to know how the data is stored.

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

Tests do not touch the network: Notion, Google, Frankfurter and the LLM providers are replaced
by fakes, and the storage by an in-memory store.

---

More features will come over time.
