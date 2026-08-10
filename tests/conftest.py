"""Shared pytest fixtures, plus a safety net against ever touching the real database.

`app.py` keeps a module-level `app = create_app()` for gunicorn/`flask run`
compatibility (see app.py), which means merely *importing* `app` runs
`db.init_db()` against whatever `db.DB_PATH` resolves to at that moment. To
guarantee the test suite can never open/bootstrap a real
`data/finances.db` - even if a developer's shell or `.env` has
FINANCE_DB_PATH pointing at real data - this module forces FINANCE_DB_PATH
to a throwaway temp path *before* importing anything project-related.
`python-dotenv`'s `load_dotenv()` (called at `app.py` import time) never
overrides an already-set environment variable, so this override wins.
"""

import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

_PLACEHOLDER_DIR = Path(tempfile.mkdtemp(prefix="finance-dashboard-test-"))
os.environ["FINANCE_DB_PATH"] = str(_PLACEHOLDER_DIR / "placeholder.db")

import pytest  # noqa: E402

import db as db_module  # noqa: E402
from app import create_app  # noqa: E402
from db_backup import (  # noqa: E402
    ACCOUNT_TRANSACTIONS_SCHEMA_SQL,
    ACCOUNTS_SCHEMA_SQL,
    IMPORT_SNAPSHOTS_SCHEMA_SQL,
    MONTHLY_SNAPSHOTS_BASE_SCHEMA_SQL,
)


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_PLACEHOLDER_DIR, ignore_errors=True)


@pytest.fixture
def app(tmp_path):
    """A Flask app wired to a fresh, isolated temp-file SQLite DB per test."""
    return create_app(db_path=tmp_path / "test.db")


@pytest.fixture
def client(app):
    """A Flask test client for the isolated per-test app."""
    return app.test_client()


@pytest.fixture
def db_conn(app):
    """A raw sqlite3 connection to the same temp DB the `app` fixture just created."""
    conn = sqlite3.connect(db_module.DB_PATH)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


@pytest.fixture
def memory_conn():
    """An in-memory, real-schema-only connection for tests that don't need the Flask app at all.

    Mirrors the pattern scripts/generate_mock_data.py::materialize_snapshots_via_recompute
    already uses: real schema constants from db_backup.py, no mocked business logic.
    """
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    for ddl in (
        ACCOUNTS_SCHEMA_SQL,
        MONTHLY_SNAPSHOTS_BASE_SCHEMA_SQL,
        IMPORT_SNAPSHOTS_SCHEMA_SQL,
        ACCOUNT_TRANSACTIONS_SCHEMA_SQL,
    ):
        conn.execute(ddl)
    yield conn
    conn.close()


@pytest.fixture
def seed_account():
    """Return a helper that inserts an account row and its monthly_snapshots column."""

    def _seed(conn, key, account_type, label=None, sort_order=0, color="#000000", is_active=1):
        conn.execute(
            "INSERT INTO accounts (key, label, is_active, sort_order, color, account_type) VALUES (?, ?, ?, ?, ?, ?)",
            (key, label or key, is_active, sort_order, color, account_type),
        )
        conn.execute(f'ALTER TABLE monthly_snapshots ADD COLUMN "{key}" REAL')
        conn.commit()

    return _seed


@pytest.fixture
def seed_month():
    """Return a helper that inserts a monthly_snapshots row for a date, if not already present."""

    def _seed(conn, date_str):
        conn.execute("INSERT OR IGNORE INTO monthly_snapshots (date) VALUES (?)", (date_str,))
        conn.commit()

    return _seed


@pytest.fixture
def add_txn():
    """Return a helper that inserts one account_transactions row."""

    def _add(
        conn,
        account_key,
        month_date,
        txn_date,
        amount,
        type_="delta",
        source="manual",
        import_snapshot_id=None,
        description=None,
    ):
        conn.execute(
            "INSERT INTO account_transactions "
            "(account_key, month_date, txn_date, description, amount, type, source, import_snapshot_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))",
            (account_key, month_date, txn_date, description, amount, type_, source, import_snapshot_id),
        )
        conn.commit()

    return _add
