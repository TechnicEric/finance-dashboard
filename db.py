"""DB bootstrapping and cross-domain query helpers shared by every blueprint in `routes/`.

Kept separate from `app.py` (which just creates the Flask app and registers
blueprints) so `routes/*.py` can import these without a circular import, and
separate from `db_backup.py` (schema DDL + backup/restore envelope) which
this module builds on.
"""

import os
import sqlite3
from calendar import monthrange
from pathlib import Path

from db_backup import (
    ACCOUNT_TRANSACTIONS_IMPORT_INDEX_SQL,
    ACCOUNT_TRANSACTIONS_INDEX_SQL,
    ACCOUNT_TRANSACTIONS_SCHEMA_SQL,
    ACCOUNTS_SCHEMA_SQL,
    IMPORT_SNAPSHOTS_SCHEMA_SQL,
    MONTHLY_SNAPSHOTS_BASE_SCHEMA_SQL,
    SEED_ACCOUNTS,
    SEED_COLORS,
    SEED_LABELS,
)

DB_PATH = Path(os.environ.get("FINANCE_DB_PATH") or (Path(__file__).parent / "data" / "finances.db"))


def month_end_date(dt):
    """Return YYYY-MM-DD string for the last day of dt's month."""
    last = monthrange(dt.year, dt.month)[1]
    return f"{dt.year:04d}-{dt.month:02d}-{last:02d}"


def get_db():
    """Open a new SQLite connection to the app database with row_factory set to sqlite3.Row."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Create tables if missing, seed default accounts, and run in-place schema migrations.

    Runs once at import time: creates the `accounts`, `monthly_snapshots`,
    `import_snapshots`, and `account_transactions` tables; seeds default
    accounts (and their monthly_snapshots columns) on first run; adds the
    `account_type` column for DBs created before it existed; and rounds any
    pre-existing balances to the nearest cent. Does not migrate pre-existing
    raw balances into `account_transactions` - run
    `scripts/migrate_to_transactions.py` once for that.
    """
    conn = get_db()
    conn.execute(ACCOUNTS_SCHEMA_SQL)
    conn.execute(MONTHLY_SNAPSHOTS_BASE_SCHEMA_SQL)
    count = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    if count == 0:
        for i, key in enumerate(SEED_ACCOUNTS):
            conn.execute(
                "INSERT INTO accounts (key, label, is_active, sort_order, color) VALUES (?, ?, 1, ?, ?)",
                (key, SEED_LABELS[key], i, SEED_COLORS[key]),
            )
            conn.execute(f'ALTER TABLE monthly_snapshots ADD COLUMN "{key}" REAL')
    conn.commit()
    # Migrate existing DBs that predate the account_type column
    cols = [c[1] for c in conn.execute("PRAGMA table_info(accounts)").fetchall()]
    if "account_type" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN account_type TEXT NOT NULL DEFAULT 'asset'")
        conn.commit()
    conn.execute(IMPORT_SNAPSHOTS_SCHEMA_SQL)
    conn.execute(ACCOUNT_TRANSACTIONS_SCHEMA_SQL)
    conn.execute(ACCOUNT_TRANSACTIONS_INDEX_SQL)
    conn.execute(ACCOUNT_TRANSACTIONS_IMPORT_INDEX_SQL)
    conn.commit()

    # Round any pre-existing balances to the nearest cent (fixes float drift from formula entry/imports)
    numeric_cols = [c[1] for c in conn.execute("PRAGMA table_info(monthly_snapshots)").fetchall() if c[2] == "REAL"]
    for col in numeric_cols:
        conn.execute(f'UPDATE monthly_snapshots SET "{col}" = ROUND("{col}", 2) WHERE "{col}" IS NOT NULL')
    conn.commit()
    conn.close()


def get_active_accounts():
    """Return active accounts as dicts, ordered by sort_order."""
    conn = get_db()
    rows = conn.execute(
        "SELECT key, label, color, account_type FROM accounts WHERE is_active=1 ORDER BY sort_order"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_all_accounts():
    """Return all accounts (active and inactive) as dicts, ordered by sort_order."""
    conn = get_db()
    rows = conn.execute(
        "SELECT key, label, color, is_active, account_type FROM accounts ORDER BY sort_order"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_months_data(all_accts):
    """Count how many recorded months have a non-zero balance for each account.

    Args:
        all_accts: List of account dicts (as returned by `get_all_accounts`).

    Returns:
        A dict mapping each account's key to its non-zero/non-null month count.
    """
    conn = get_db()
    months_data = {}
    for acct in all_accts:
        key = acct["key"]
        count = conn.execute(
            f'SELECT COUNT(*) FROM monthly_snapshots WHERE "{key}" IS NOT NULL AND "{key}" != 0'
        ).fetchone()[0]
        months_data[key] = count
    conn.close()
    return months_data


def all_snapshots():
    """Return all monthly_snapshots rows as dicts, ordered by date."""
    conn = get_db()
    rows = conn.execute("SELECT * FROM monthly_snapshots ORDER BY date").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def latest_snapshot():
    """Return the most recent monthly_snapshots row as a dict, or {} if none exist."""
    conn = get_db()
    row = conn.execute("SELECT * FROM monthly_snapshots ORDER BY date DESC LIMIT 1").fetchone()
    conn.close()
    return dict(row) if row else {}


def has_data(row):
    """Return True if a monthly_snapshots row has any recorded value beyond its date/label."""
    return any(v is not None for k, v in row.items() if k not in ("id", "date", "career_label"))
