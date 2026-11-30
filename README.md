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
- **Monthly entry** — each account's balance for a month is *derived*, never typed in
  directly: every dollar that affects it is a dated transaction (an imported statement
  line, or a manual entry you add by hand, either a `+`/`-` delta or a "set balance to"
  reading). The displayed balance is always the replay of that month's transactions on
  top of the account's running total, so editing or deleting one transaction can never
  silently corrupt an unrelated manual adjustment.
- **Statement import** — upload a bank statement (PDF or CSV) and have it parsed into
  transaction lines:
  - Heuristic/regex parsing works out of the box (`parsers/pdf_parser.py`,
    `parsers/csv_parser.py`).
  - Optional LLM-assisted parsing (`parsers/llm_parser.py`, via the Anthropic API) improves
    extraction accuracy on messier PDFs. Account numbers and other PII are redacted
    before anything is sent to the API. This is entirely optional — parsing falls back
    to heuristics if no API key is configured.
  - Imports are previewed first; nothing is written to your balances until you save the
    import snapshot, which inserts one transaction per assigned line. Deleting a saved
    import removes exactly those transactions and recomputes balances from scratch —
    never a delta guessed against whatever the balance currently shows.
- **Backup & restore** — export/import your entire database as a versioned JSON file,
  plus CSV export.
- **Mock data generator** — generate a reproducible fake dataset for local development
  or demos, without touching your real financial data.

## Architecture

A small Flask monolith — no build step, no SPA framework:

- **Backend**: Flask 3, routes grouped by domain into blueprints under `routes/`
  (`app.py` just creates the app and registers them). Server-rendered Jinja2 templates
  (`templates/*.html`) with vanilla JS and Plotly.js (loaded via CDN) for charts —
  no React/Vue/webpack.
- **Database**: SQLite (`data/finances.db`), accessed via the standard library's
  `sqlite3` module directly — no ORM, no migration framework. `db.py` holds connection
  setup and query helpers shared across blueprints; schema and backup/restore logic
  live in `db_backup.py` (see [Data model](#data-model)).
- **Statement parsing**: `parsers/pdf_parser.py` (heuristic PDF text extraction),
  `parsers/csv_parser.py` (bank CSV column-alias detection), `parsers/llm_parser.py`
  (optional Claude-powered extraction).
- **Production serving**: Gunicorn (see `deploy/DEPLOYMENT.md`, kept local/untracked
  since it documents this specific deployment).

### Routes

| Route | Purpose |
|---|---|
| `GET /` | Dashboard: net worth chart, breakdown, allocation trend, account trends |
| `GET /projected` | Projected net worth: compound-interest calculator overlaid on historical data |
| `GET/POST /entry` | Monthly entry page (date/life-update label only — balances come from transactions) |
| `GET /accounts` | Account list/management page |
| `POST /accounts` | Create an account |
| `PATCH /api/accounts/<key>` | Update an account (`label`, `account_type`, and/or `is_active`) |
| `DELETE /api/accounts/<key>` | Delete an account (and its transactions) |
| `GET /transactions` | Transaction/import history view |
| `GET /api/months/<month>` | Cached balances/net worth for a given `YYYY-MM` |
| `DELETE /api/months/<month>` | Delete a month's data and cascade-recompute forward |
| `GET /api/months/<month>/transactions` | List that month's transactions |
| `POST /api/months/<month>/transactions` | Add a manual transaction (`delta` or `absolute`) |
| `PATCH /api/transactions/<id>` | Edit a manual transaction |
| `DELETE /api/transactions/<id>` | Delete a manual transaction |
| `POST /api/statement-previews` | Upload and parse a PDF/CSV statement (preview only) |
| `GET /api/import-snapshots` | List saved import snapshots |
| `POST /api/import-snapshots` | Persist a parsed statement as transactions |
| `DELETE /api/import-snapshots/<id>` | Delete a saved import and its linked transactions |
| `GET /export` | CSV export |
| `GET /backups` | Full database export (JSON) |
| `POST /backups/restore` | Restore database from a JSON export |

## Data model

Four SQLite tables, defined in `db_backup.py`. There are no foreign keys — the tables
are related by account `key` and snapshot `date`/`month_date` convention rather than
relational constraints.

- **`accounts`** — `id, key, label, is_active, sort_order, color, account_type`.
  `account_type` is one of `asset`, `liability`, `income`, `expense`, `miscellaneous`
  (canonical set in `db_backup.ACCOUNT_TYPES`). Only `asset`/`liability` feed net worth
  and only `income`/`expense` feed cash flow; `miscellaneous` accounts are excluded from
  both by design — they exist purely to track a balance over time.
- **`account_transactions`** — the source of truth for every account balance:
  `id, account_key, month_date, txn_date, description, amount, type, source,
  import_snapshot_id, created_at`. `type` is `delta` (add/subtract a change) or
  `absolute` (set the balance to this value); `source` is `manual` or `import`
  (`import_snapshot_id` links import-sourced rows back to the `import_snapshots` row
  that created them). `balances.recompute_account_balances` replays a month's
  transactions on top of the account's prior cached balance (for `asset`/`liability`
  accounts, which carry forward month to month) or from 0 (for `income`/`expense`/
  `miscellaneous` accounts, which represent that single month's flow, not a running
  balance) to produce the cached value written into `monthly_snapshots`. It is the
  *only* place a balance column is ever written — there is no direct "type a new
  balance" path anymore.
- **`monthly_snapshots`** — one row per month (`date` is unique), plus `net_worth` and
  `career_label`. In addition to those fixed columns, there is **one dynamic column per
  account key**, added or dropped via `ALTER TABLE` as accounts are created or deleted.
  These per-account columns are a **cache** of `account_transactions`, kept in sync by
  `balances.recompute_account_balances`/`recompute_net_worth` — not a place to write
  balances directly.
- **`import_snapshots`** — one row per imported bank statement: `id, month_date,
  imported_at, filename, lines`, where `lines` is a JSON array of parsed transaction
  lines (each with an `account_key` and `amount`), kept as a display/audit record
  (including skipped/unassigned lines, which have no equivalent in
  `account_transactions`). Saving an import also inserts one `account_transactions` row
  per assigned line.

**A naming note**: "snapshot" refers to two different things in this codebase.
`monthly_snapshots` are net-worth/balance-sheet rows (what powers the dashboard).
`import_snapshots` are saved statement imports (what powers the transactions view).
An uploaded statement only becomes an `import_snapshots` row — and only then affects
`monthly_snapshots` (by inserting `account_transactions` rows and recomputing) — once
you explicitly save it; uploading alone just produces a preview.

Existing databases created before this transaction model was introduced have raw
`monthly_snapshots` balances with no `account_transactions` history behind them. Run
`python scripts/migrate_to_transactions.py` once to convert each existing (account,
month) balance into an equivalent `absolute` transaction, preserving history exactly.

## Getting started

Prerequisites: Python 3.

```bash
pip install -r requirements.txt
python app.py
```

The app runs at `http://localhost:5001`.

### Mac app (click-to-open)

On macOS you can skip the terminal entirely:

```bash
bash deploy/macos/build_app.sh
```

This builds `~/Applications/Finance Dashboard.app` (and a Desktop shortcut). Clicking it
starts the server inside the app and opens the dashboard in its own native window
(pywebview); quitting the app stops the server. It's a thin launcher: it runs
`desktop.py` from this repo's `.venv`, so code changes and `git pull`s apply on the next
launch without rebuilding, and data stays in `data/finances.db`. It's built with py2app in alias mode, so
the Dock shows its own name and icon. Rebuild only if the repo or `.venv` moves, or the
icon (`deploy/macos/icon.svg`) or `requirements-desktop.txt` changes.

- Serves on `127.0.0.1:5002` only (override with `FINANCE_DESKTOP_PORT`), so it can run
  alongside `python app.py` on 5001. Use `python app.py` when you want iPhone access.
- Server output and startup errors go to `data/desktop.log`. The window's
  localStorage (projection assumptions) persists in
  `~/Library/WebKit/local.finance-dashboard`.
- Charts load Plotly from a CDN, so they need an internet connection.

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
app.py                  Flask app factory: creates the app, registers routes/ blueprints, runs the dev server
desktop.py              Mac desktop entry point: Flask in a thread + a pywebview window (see Mac app)
db.py                    DB connection setup + query helpers shared across blueprints
routes/
  dashboard.py            GET /, GET /projected
  entry.py                 GET/POST /entry
  accounts.py               GET/POST /accounts, /api/accounts/<key>
  transactions.py            GET /transactions, /api/months/*, /api/transactions/<id>
  imports.py                  /api/statement-previews, /api/import-snapshots*
  backups.py                   /export, /backups, /backups/restore
db_backup.py             Schema DDL + JSON export/import/validate/restore logic
parsers/
  pdf_parser.py           Heuristic PDF statement parsing
  csv_parser.py           CSV statement parsing (bank column-alias detection)
  llm_parser.py           Optional Claude-assisted statement parsing
templates/                Jinja2 templates (base.html, index.html, projected.html, entry.html, accounts.html, transactions.html)
static/
  js/projection-math.js    Pure net-worth projection math used by templates/projected.html
  js/projection-math.test.js  Vitest unit tests for the above
scripts/
  generate_mock_data.py   Generates a reproducible fake dataset
  smoke_test_import.py    Manual heuristic-vs-LLM parsing comparison script
tests/
  conftest.py             Shared pytest fixtures (isolated temp-file SQLite DB per test)
  unit/                   Pure-function tests (parsers, validators, key generation)
  integration/            Flask route tests, balances recompute, backup round-trip, parsers
data/                     SQLite database + backups (gitignored — real financial data)
deploy/
  gunicorn.conf.py        Production WSGI server config
  deploy.sh               Deployment script
  macos/build_app.sh      Builds the "Finance Dashboard.app" launcher (setup_app.py, icon.svg)
  DEPLOYMENT.md           Local-only deployment notes (gitignored)
.github/workflows/ci.yml Runs pytest+ruff and vitest on every push/PR
package.json              Vitest dev dependency + `npm test` script
```

## Backup & data safety

Real financial data never leaves your machine unless you choose to send statements
through the optional LLM parser. `.gitignore` excludes `data/finances.db`,
`data/finances.mock.db`, `data/backups/`, and `.env` so they can't be committed by
accident.

Use `GET /backups` to download a full JSON snapshot of your database
(`SCHEMA_VERSION`-tagged for forward compatibility) and `POST /backups/restore` to restore
from one. `GET /export` produces a CSV export for use outside the app.

## Deployment

Production deployment (Gunicorn + systemd) is documented in `deploy/DEPLOYMENT.md`,
which is gitignored since it describes this installation's specific host setup rather
than general project information.

## Testing

Two automated test suites, both run in CI (`.github/workflows/ci.yml`) on every push
and pull request:

- **Python** ([pytest](https://docs.pytest.org/)), covering the backend:
  ```bash
  pip install -r requirements-dev.txt
  pytest
  ```
  - `tests/unit/` — pure functions: amount/formula parsing (`balances.py`), date
    helpers (`db.py`), backup payload validation (`db_backup.validate_payload`),
    account key generation, and the CSV/PDF/LLM statement parsers' helper functions.
  - `tests/integration/` — `balances.recompute_account_balances`/`recompute_net_worth`
    against a real in-memory schema (carry-forward vs. flow-account semantics,
    rounding, transaction ordering, incremental vs. full replay); a full
    `dump_database`/`restore_database` round-trip; every Flask route via
    `app.test_client()` (including a regression test asserting statement preview
    truly never writes to the database, and that deleting an import recomputes from
    scratch rather than subtracting); and the CSV/PDF/LLM parsers exercised end to
    end with fake files/fake `pdfplumber`/fake Anthropic client — no real network
    calls are ever made.
  - `tests/conftest.py` forces `FINANCE_DB_PATH` to a throwaway temp file *before*
    `app`/`db` are imported, and hands each test its own isolated SQLite database via
    `create_app(db_path=...)`. Running the suite can never read or write your real
    `data/finances.db`.
  - Coverage ([pytest-cov](https://pytest-cov.readthedocs.io/), config in
    `pyproject.toml`'s `[tool.coverage.*]`): `pytest --cov --cov-report=term-missing`.
    Scoped to the app's own modules (`tests/`, `scripts/`, `deploy/`, `static/`,
    `venv/` are excluded). In CI, the report is posted to the workflow run's job
    summary rather than just the raw log.
- **JavaScript** ([Vitest](https://vitest.dev/)), covering the one template with real
  client-side computation:
  ```bash
  npm install
  npm test
  ```
  `static/js/projection-math.js` holds the pure net-worth projection math
  (compounding, historical CAGR, goal search, optimistic/pessimistic bands) used by
  `templates/projected.html`; `static/js/projection-math.test.js` unit tests it
  directly. This is the only JS in the app with build/test tooling — the rest of the
  templates are DOM/`fetch()` orchestration covered instead by the Python route tests.

`scripts/smoke_test_import.py` remains a manual script for comparing heuristic vs.
LLM-assisted statement parsing output against a real statement file — it's not part
of either automated suite.

Pre-commit (below) only lints/formats; it does not run either test suite.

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
