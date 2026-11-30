# CLAUDE.md

Guidance for Claude Code sessions working in this repo. See `README.md` for the
full human-facing description.

## Summary

Self-hosted, single-user personal finance/net-worth tracker. Flask monolith,
server-rendered Jinja templates, SQLite via raw `sqlite3` (no ORM), no frontend
build step, Plotly.js loaded via CDN for charts. No authentication.

## Running it

```bash
pip install -r requirements.txt
python app.py
```

Dev server runs at `http://localhost:5001` (`app.py`, bottom of file).

Mac desktop app: `bash deploy/macos/build_app.sh` builds `~/Applications/Finance
Dashboard.app`, a py2app alias-mode launcher (`deploy/macos/setup_app.py`) that runs `desktop.py` from this repo's `.venv`
(werkzeug server on `127.0.0.1:5002` in a thread + a pywebview window; closing the
window stops the server). Desktop-only deps (pywebview/PyObjC) are in
`requirements-desktop.txt`, kept out of `requirements.txt` so the Linux deploy and CI
don't need them — keep `import webview` inside `desktop.main()` so tests can import
the module. The port must stay fixed: `projected.html`'s localStorage is per-origin.

Lint/format with Ruff (config in `pyproject.toml`): `ruff check .` (`--fix` to
autofix) and `ruff format .`. Run `pre-commit install` once to have both run
automatically on `git commit` — pre-commit only lints/formats, it does not run
the test suite.

Automated tests: `pip install -r requirements-dev.txt && pytest` runs the Python
suite (`tests/unit/` pure functions, `tests/integration/` Flask routes/balances
recompute/parsers/backup round-trip); `npm install && npm test` runs the Vitest
suite for `static/js/projection-math.js`. Both run in CI
(`.github/workflows/ci.yml`) on every push/PR. `tests/conftest.py` forces
`FINANCE_DB_PATH` to a throwaway temp file before `app`/`db` are ever imported
and gives each test its own isolated SQLite DB via `create_app(db_path=...)`, so
running the suite can never read or write your real `data/finances.db`.
`scripts/smoke_test_import.py` is still a manual comparison script, not part of
this suite — don't treat it as one. When changing behavior, add/update a test
alongside running the app and exercising the relevant route(s) directly.

Coverage: `pytest --cov --cov-report=term-missing` (config in `pyproject.toml`'s
`[tool.coverage.*]`, scoped to the app's own modules — `tests/`, `scripts/`,
`deploy/`, `static/`, `venv/` excluded). CI posts the report to the workflow
run's job summary. Python only for now — the JS suite is one small, easily
eyeballed file.

## Architecture at a glance

- `app.py` — app factory only: creates the Flask app, registers the blueprints from
  `routes/`, calls `db.init_db()`, and runs the dev server. No route handlers live
  here.
- `routes/` — one blueprint module per domain (see README's route table for the full
  list): `dashboard.py` (`/`, `/projected`), `entry.py` (`/entry`), `accounts.py`
  (`/accounts` + `/api/accounts/*`), `transactions.py` (`/transactions` +
  `/api/months/*` + `/api/transactions/*`), `imports.py` (`/api/statement-previews` +
  `/api/import-snapshots/*`), `backups.py` (`/export`, `/backups*`).
- `db.py` — `DB_PATH`, `get_db()`/`init_db()`, and the cross-domain query helpers
  (`get_all_accounts`, `all_snapshots`, `month_end_date`, etc.) that multiple
  blueprints depend on. Not to be confused with `db_backup.py` below — `db.py` is
  runtime plumbing, `db_backup.py` is schema/backup format.
- `db_backup.py` — single source of truth for the SQLite schema (DDL) and the JSON
  backup/restore envelope shape. `db.py::init_db()` and
  `scripts/generate_mock_data.py` both import from here rather than redefining schema.
- `parsers/` — statement parsing, one module per input format: `pdf_parser.py`,
  `csv_parser.py`, `llm_parser.py`. `llm_parser.py` calls the Anthropic API
  (`claude-haiku-4-5`) and redacts PII/account numbers before sending; falls back to
  heuristic parsing if `ANTHROPIC_API_KEY` isn't set.
- `templates/*.html` — server-rendered Jinja2, enhanced with plain `fetch()`/vanilla JS
  and Plotly. No React/Vue/build tooling — don't introduce any.

## Data model quick reference

Four tables, no foreign keys (related by `key`/`date` convention — see `db_backup.py`):

- `accounts` — one row per account/category (`key, label, is_active, sort_order,
  color, account_type`).
- `account_transactions` — the source of truth for every account balance. Each row is
  a dated, typed entry (`type`: `delta` add/subtract, or `absolute` set-to; `source`:
  `manual` or `import`) — never a directly-typed "resulting balance." See
  `balances.py`.
- `monthly_snapshots` — one row per month, plus **one dynamic column per account key**
  (added/dropped via `ALTER TABLE`). This is a pivoted balance sheet, but the per-account
  columns are a **cache** derived from `account_transactions` by
  `balances.recompute_account_balances`/`recompute_net_worth` — not a normal
  fixed-schema table, and not something to write to directly outside `balances.py`.
- `import_snapshots` — one row per imported statement; parsed lines (including
  skipped/unassigned ones) live as a JSON blob in the `lines` column, kept as a
  display/audit record. Saving an import also inserts one `account_transactions` row
  per assigned line.

Watch the naming: `monthly_snapshots` (net worth/balances) and `import_snapshots`
(saved statement imports) are different things that both get called "snapshot" in
conversation and code.

## Conventions to preserve

- No ORM, no migration framework — this is intentional. Schema changes go in
  `db_backup.py` (DDL + `dump_database`/`restore_database`/`validate_payload`), not
  scattered `ALTER TABLE` calls elsewhere, so backup/restore and mock-data generation
  stay in sync with the live schema.
- `data/` (SQLite files, backups) and `.env` must stay gitignored — they contain real
  financial data and secrets. Don't remove those `.gitignore` entries or add code that
  writes real data outside `data/`.
- Money values are rounded to 2 decimal places; preserve that when touching balance
  math (see `balances.recompute_account_balances`, the only place `monthly_snapshots`
  balance columns are written).
- Account balances are never typed in directly — every dollar is a transaction (see
  `account_transactions` above). Don't reintroduce a raw editable balance field; add a
  transaction (manual or import-sourced) and let recompute derive the balance instead.
- Uploading a statement (`POST /api/statement-previews`) must remain preview-only — it
  should never write to the database. Only `POST /api/import-snapshots` (which inserts
  transactions) or deleting/editing one (which removes/replaces them, then recomputes)
  should mutate balances.
- Routes are grouped by domain into blueprints under `routes/`, not left in `app.py` or
  split some other way (e.g. by HTTP verb or page-vs-API) — put a new route in the
  existing blueprint whose domain it matches, or add a new blueprint module + register
  it in `app.py` if it's a genuinely new domain. `url_for()` calls need the
  blueprint-qualified endpoint name (e.g. `url_for("accounts.accounts")`, not
  `url_for("accounts")`).

## Where to look for X

- Add/change a route → the matching file in `routes/` (see *Architecture at a
  glance*); register new blueprints in `app.py`
- Add/change a DB helper shared across routes → `db.py`
- Change the DB schema or backup format → `db_backup.py`
- Change how a bank statement format is parsed → `parsers/pdf_parser.py` /
  `parsers/csv_parser.py` / `parsers/llm_parser.py`
- Change dashboard charts → `templates/index.html` (Plotly calls) + `routes/dashboard.py`
- Change the net worth projection calculator → the pure math (compounding, historical
  CAGR, goal search, optimistic/pessimistic bands) lives in
  `static/js/projection-math.js` (unit tested by `static/js/projection-math.test.js`
  via Vitest — see `package.json`), exposed as `window.ProjectionMath` for the plain
  `<script>` in `templates/projected.html` that still holds the DOM wiring and
  `localStorage` assumption persistence. The `/projected` route in
  `routes/dashboard.py` only supplies the historical `chart_data`.
- Generate test/demo data → `scripts/generate_mock_data.py`
- Change how account balances are derived/cached → `balances.py`
  (`recompute_account_balances`/`recompute_net_worth`), not `app.py`
- One-time conversion of a pre-transaction-model database →
  `scripts/migrate_to_transactions.py`
- Add/change automated tests → `tests/unit/` (pure functions) or
  `tests/integration/` (Flask routes, balances recompute, db backup round-trip,
  parsers) for Python; `static/js/*.test.js` for the projection-math Vitest suite.
  Shared pytest fixtures (`app`, `client`, `db_conn`, `memory_conn`, `seed_account`,
  `seed_month`, `add_txn`) live in `tests/conftest.py`.
