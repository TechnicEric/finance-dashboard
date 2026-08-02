# finance-dashboard

A self-hosted, single-user personal finance and net worth tracker.

## What this is

This is a private alternative to services like Mint or YNAB: a small Flask app you run
yourself, backed by a local SQLite database, that tracks your account balances month by
month and visualizes your net worth over time. It's built for one person managing their
own finances who wants full control over where their financial data lives — there's no
sign-up, no cloud sync, and no third party ever sees your numbers unless you explicitly
enable optional LLM-assisted statement parsing.

There is no authentication or multi-user support. It's meant to run locally or on a
home server that only you can reach.

## Live demo

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/ericrom1228/finance-dashboard)

Click the badge to launch your own private, throwaway sandbox in GitHub
Codespaces, pre-loaded with 60 months (5 years) of mock data. The app starts
automatically and opens in a browser preview — nothing to install, nothing you
do there touches anyone else's data, and deleting the codespace discards it
entirely. (Since this app has no authentication, this is intentionally a
personal sandbox per visitor rather than one shared public URL.)

## Features

- **Net worth dashboard** — net worth over time, asset/liability breakdown, allocation
  trend, and per-account trend charts (Plotly), with time-range filtering and
  click-to-inspect snapshot markers. Hovering a point on the net worth chart shows that
  month's full per-account balance breakdown.
- **Projected net worth** — a compound-interest-style calculator that overlays a future
  projection on top of your real net worth history, with a 5Y/10Y/20Y/30Y horizon picker.
  Expected annual and monthly return % (kept in sync via true compounding, not a nominal
  `/12` approximation) default to your own historical CAGR when there's enough data to
  compute one. Also supports a monthly contribution amount, a goal net worth with a
  "when will I reach it" estimate, and an adjustable optimistic/pessimistic range band
  (± percentage points on the annual rate). Assumptions persist across page visits via
  `localStorage` — nothing is written to the database, since this is a pure what-if tool.
- **Account management** — create, rename, change type, activate/deactivate, and delete
  accounts, each tagged as `asset`, `liability`, `income`, `expense`, or `miscellaneous`.
  Asset/liability accounts feed net worth, income/expense accounts feed monthly cash
  flow; `miscellaneous` accounts are tracked over time (they show up in the trends
  chart) but are intentionally excluded from both calculations. "Change Type" moves an
  account between categories after creation without deleting/recreating it.
- **Monthly entry** — a form for entering each account's balance for a month, with
  support for simple formulas in fields.
- **Statement import** — upload a bank statement (PDF or CSV) and have it parsed into
  transaction lines:
  - Heuristic/regex parsing works out of the box (`pdf_parser.py`, `csv_parser.py`).
  - Optional LLM-assisted parsing (`llm_parser.py`, via the Anthropic API) improves
    extraction accuracy on messier PDFs. Account numbers and other PII are redacted
    before anything is sent to the API. This is entirely optional — parsing falls back
    to heuristics if no API key is configured.
  - Imports are previewed first; nothing is written to your balances until you save the
    import snapshot. Deleting a saved import automatically reverses its effect on the
    corresponding month's balances.
- **Backup & restore** — export/import your entire database as a versioned JSON file,
  plus CSV export.
- **Mock data generator** — generate a reproducible fake dataset for local development
  or demos, without touching your real financial data.

## Architecture

A small Flask monolith — no build step, no SPA framework:

- **Backend**: Flask 3, all routes in `app.py`. Server-rendered Jinja2 templates
  (`templates/*.html`) with vanilla JS and Plotly.js (loaded via CDN) for charts —
  no React/Vue/webpack.
- **Database**: SQLite (`data/finances.db`), accessed via the standard library's
  `sqlite3` module directly — no ORM, no migration framework. Schema and backup/restore
  logic live in `db_backup.py` (see [Data model](#data-model)).
- **Statement parsing**: `pdf_parser.py` (heuristic PDF text extraction), `csv_parser.py`
  (bank CSV column-alias detection), `llm_parser.py` (optional Claude-powered
  extraction).
- **Production serving**: Gunicorn (see `DEPLOYMENT.md`, kept local/untracked since it
  documents this specific deployment).

### Routes

| Route | Purpose |
|---|---|
| `GET /` | Dashboard: net worth chart, breakdown, allocation trend, account trends |
| `GET /projected` | Projected net worth: compound-interest calculator overlaid on historical data |
| `GET/POST /entry` | Monthly balance entry form |
| `GET /accounts` | Account list/management page |
| `POST /accounts/add` | Create an account |
| `POST /accounts/<key>/toggle` | Activate/deactivate an account |
| `POST /accounts/<key>/rename` | Rename an account |
| `POST /accounts/<key>/retype` | Change an account's `account_type` |
| `POST /accounts/<key>/delete` | Delete an account |
| `GET /transactions` | Transaction/import history view |
| `POST /delete-month` | Delete a month's data |
| `POST /parse-statement` | Upload and parse a PDF/CSV statement (preview only) |
| `POST /save-import-snapshot` | Persist a parsed statement, applying it to balances |
| `GET /api/import-snapshots` | List saved import snapshots |
| `DELETE /api/import-snapshots/<id>` | Delete a saved import, reversing its balance effect |
| `GET /api/month-data` | JSON data feeding the dashboard charts |
| `GET /export` | CSV export |
| `GET /backup/export` | Full database export (JSON) |
| `POST /backup/import` | Restore database from a JSON export |

## Data model

Three SQLite tables, defined in `db_backup.py`. There are no foreign keys — the tables
are related by account `key` and snapshot `date`/`month_date` convention rather than
relational constraints.

- **`accounts`** — `id, key, label, is_active, sort_order, color, account_type`.
  `account_type` is one of `asset`, `liability`, `income`, `expense`, `miscellaneous`
  (canonical set in `db_backup.ACCOUNT_TYPES`). Only `asset`/`liability` feed net worth
  and only `income`/`expense` feed cash flow; `miscellaneous` accounts are excluded from
  both by design — they exist purely to track a balance over time.
- **`monthly_snapshots`** — one row per month (`date` is unique), plus `net_worth` and
  `career_label`. In addition to those fixed columns, there is **one dynamic column per
  account key**, added or dropped via `ALTER TABLE` as accounts are created or deleted.
  This makes the table a pivoted, point-in-time balance sheet: one row per month, one
  column per account.
- **`import_snapshots`** — one row per imported bank statement: `id, month_date,
  imported_at, filename, lines`, where `lines` is a JSON array of parsed transaction
  lines (each with an `account_key` and `amount`). This is where transaction data
  actually lives — there is no separate `transactions` table.

**A naming note**: "snapshot" refers to two different things in this codebase.
`monthly_snapshots` are net-worth/balance-sheet rows (what powers the dashboard).
`import_snapshots` are saved statement imports (what powers the transactions view).
An uploaded statement only becomes an `import_snapshots` row — and only then applies to
the matching `monthly_snapshots` row — once you explicitly save it; uploading alone just
produces a preview.

## Getting started

Prerequisites: Python 3.

```bash
pip install -r requirements.txt
python app.py
```

The app runs at `http://localhost:5001`.

### Configuration

Configuration is via a `.env` file (not committed) or environment variables. Both are
optional:

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Enables LLM-assisted statement parsing. Without it, statement import still works via heuristic parsing. |
| `FINANCE_DB_PATH` | Overrides the SQLite database path. Defaults to `data/finances.db`. |

### Demo/mock data

To try the app without entering real financial data:

```bash
python scripts/generate_mock_data.py --months 24 --seed 1 --load-into data/finances.mock.db
```

or generate a dataset and restore it through the app's Backup → Restore UI.

## Project structure

```
app.py                  Flask app: all routes, request handling, formula evaluation
db_backup.py             Schema DDL + JSON export/import/validate/restore logic
pdf_parser.py             Heuristic PDF statement parsing
csv_parser.py             CSV statement parsing (bank column-alias detection)
llm_parser.py             Optional Claude-assisted statement parsing
templates/                Jinja2 templates (base.html, index.html, projected.html, entry.html, accounts.html, transactions.html)
static/                   Static assets (charts are loaded via CDN, so this is mostly empty)
scripts/
  generate_mock_data.py   Generates a reproducible fake dataset
  smoke_test_import.py    Manual heuristic-vs-LLM parsing comparison script
data/                     SQLite database + backups (gitignored — real financial data)
gunicorn.conf.py          Production WSGI server config
deploy.sh                 Deployment script (see DEPLOYMENT.md)
```

## Backup & data safety

Real financial data never leaves your machine unless you choose to send statements
through the optional LLM parser. `.gitignore` excludes `data/finances.db`,
`data/finances.mock.db`, `data/backups/`, and `.env` so they can't be committed by
accident.

Use `GET /backup/export` to download a full JSON snapshot of your database
(`SCHEMA_VERSION`-tagged for forward compatibility) and `POST /backup/import` to restore
from one. `GET /export` produces a CSV export for use outside the app.

## Deployment

Production deployment (Gunicorn + systemd) is documented in `DEPLOYMENT.md`, which is
gitignored since it describes this installation's specific host setup rather than
general project information.

## Testing

There is no automated test suite yet. `scripts/smoke_test_import.py` is a manual script
for comparing heuristic vs. LLM-assisted statement parsing output against a sample file.

## Linting & formatting

Python code is linted and formatted with [Ruff](https://docs.astral.sh/ruff/) (config
in `pyproject.toml`), enforced via [pre-commit](https://pre-commit.com/):

```bash
pip install -r requirements-dev.txt
pre-commit install
```

Once installed, `git commit` automatically lints and formats staged files. To run it
manually:

```bash
ruff check . --fix
ruff format .
```
