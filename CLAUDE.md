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

Dev server runs at `http://localhost:5001` (`app.py:1164`).

Lint/format with Ruff (config in `pyproject.toml`): `ruff check .` (`--fix` to
autofix) and `ruff format .`. Run `pre-commit install` once to have both run
automatically on `git commit`. There is still no automated test suite —
`scripts/smoke_test_import.py` is a manual comparison script, not a test — don't
treat it as one. Verify changes by running the app and exercising the relevant
route(s) directly.

## Architecture at a glance

- `app.py` — every Flask route lives here (see README's route table). No blueprints,
  no separate router modules.
- `db_backup.py` — single source of truth for the SQLite schema (DDL) and the JSON
  backup/restore envelope shape. `app.py::init_db()` and
  `scripts/generate_mock_data.py` both import from here rather than redefining schema.
- `pdf_parser.py` / `csv_parser.py` / `llm_parser.py` — statement parsing, one file per
  input format. `llm_parser.py` calls the Anthropic API (`claude-haiku-4-5`) and
  redacts PII/account numbers before sending; falls back to heuristic parsing if
  `ANTHROPIC_API_KEY` isn't set.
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

## Where to look for X

- Add/change a route → `app.py`
- Change the DB schema or backup format → `db_backup.py`
- Change how a bank statement format is parsed → `pdf_parser.py` / `csv_parser.py` /
  `llm_parser.py`
- Change dashboard charts → `templates/index.html` (Plotly calls) + `/api/month-data`
  in `app.py`
- Change the net worth projection calculator → `templates/projected.html`. All
  projection math (compounding, historical CAGR, goal search, optimistic/pessimistic
  bands) and assumption persistence (`localStorage`, not the DB) live client-side in
  that template's inline `<script>`; the `/projected` route in `app.py` only supplies
  the historical `chart_data`.
- Generate test/demo data → `scripts/generate_mock_data.py`
- Change how account balances are derived/cached → `balances.py`
  (`recompute_account_balances`/`recompute_net_worth`), not `app.py`
- One-time conversion of a pre-transaction-model database →
  `scripts/migrate_to_transactions.py`
