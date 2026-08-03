"""Shared schema and full-database backup/restore logic.

Single source of truth for the SQLite table DDL and the JSON export/import
envelope shape, used by app.py (for /backup/export, /backup/import, and
init_db()) and by scripts/generate_mock_data.py, so the schema and shape are
never defined twice.
"""

import json
import re
from datetime import datetime

SCHEMA_VERSION = 2

KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
ACCOUNT_TYPES = {"asset", "liability", "income", "expense", "miscellaneous"}
TRANSACTION_TYPES = {"delta", "absolute"}
TRANSACTION_SOURCES = {"manual", "import"}

ACCOUNTS_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT UNIQUE NOT NULL,
        label TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        sort_order INTEGER NOT NULL DEFAULT 0,
        color TEXT NOT NULL DEFAULT '#94a3b8',
        account_type TEXT NOT NULL DEFAULT 'asset'
    )
"""

MONTHLY_SNAPSHOTS_BASE_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS monthly_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT NOT NULL UNIQUE,
        net_worth REAL,
        career_label TEXT
    )
"""

IMPORT_SNAPSHOTS_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS import_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        month_date TEXT NOT NULL,
        imported_at TEXT NOT NULL,
        filename TEXT,
        lines TEXT NOT NULL
    )
"""

# account_transactions is the source of truth for account balances: each row
# is either a `delta` (add/subtract a change) or `absolute` (set the balance
# to this value) entry, dated and attributed to a `source` (`manual` or
# `import`). monthly_snapshots' per-account columns are a derived cache of
# replaying these rows, written only by balances.recompute_account_balances -
# never directly. Related to accounts/monthly_snapshots/import_snapshots by
# convention (account_key/month_date/import_snapshot_id), no FK constraints,
# consistent with the rest of this schema.
ACCOUNT_TRANSACTIONS_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS account_transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_key TEXT NOT NULL,
        month_date TEXT NOT NULL,
        txn_date TEXT NOT NULL,
        description TEXT,
        amount REAL NOT NULL,
        type TEXT NOT NULL DEFAULT 'delta',
        source TEXT NOT NULL DEFAULT 'manual',
        import_snapshot_id INTEGER,
        created_at TEXT NOT NULL
    )
"""
ACCOUNT_TRANSACTIONS_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_account_transactions_account_month ON account_transactions(account_key, month_date)"
)
ACCOUNT_TRANSACTIONS_IMPORT_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_account_transactions_import ON account_transactions(import_snapshot_id)"
)

# Default accounts used both for first-run bootstrap (app.py::init_db) and
# for generating mock data with familiar/consistent colors.
SEED_ACCOUNTS = ["checking", "saving", "k401", "roth", "hsa", "robinhood", "crypto", "car"]
SEED_LABELS = {
    "checking": "Checking",
    "saving": "Savings",
    "k401": "401(k)",
    "roth": "Roth IRA",
    "hsa": "HSA",
    "robinhood": "Robinhood",
    "crypto": "Crypto",
    "car": "Car",
}
SEED_COLORS = {
    "checking": "#6366f1",
    "saving": "#22d3ee",
    "k401": "#22c55e",
    "roth": "#f59e0b",
    "hsa": "#ec4899",
    "robinhood": "#8b5cf6",
    "crypto": "#14b8a6",
    "car": "#f97316",
}
EXTRA_COLORS = ["#a855f7", "#ef4444", "#84cc16", "#06b6d4", "#fb923c", "#34d399", "#f43f5e", "#eab308", "#38bdf8"]

_BASE_SNAPSHOT_COLS = {"date", "net_worth", "career_label"}


def dump_database(conn):
    """Read the full database into one JSON-serializable backup envelope.

    Reads accounts, monthly_snapshots (dynamic columns via PRAGMA),
    import_snapshots (with each row's `lines` JSON blob decoded back into
    a list), and account_transactions (with `import_snapshot_id` translated
    into a position index into the `import_snapshots` list, since raw ids
    aren't stable across a restore's DROP/recreate).

    Args:
        conn: An open sqlite3 connection.

    Returns:
        A dict with `schema_version`, `exported_at`, `accounts`,
        `monthly_snapshots`, `import_snapshots`, and `account_transactions`
        keys.
    """
    accounts = [
        dict(r)
        for r in conn.execute(
            "SELECT key, label, is_active, sort_order, color, account_type FROM accounts ORDER BY sort_order"
        ).fetchall()
    ]

    snapshot_cols = [c[1] for c in conn.execute("PRAGMA table_info(monthly_snapshots)").fetchall() if c[1] != "id"]
    col_list = ", ".join(f'"{c}"' for c in snapshot_cols)
    snapshots = [dict(r) for r in conn.execute(f"SELECT {col_list} FROM monthly_snapshots ORDER BY date").fetchall()]

    import_rows = conn.execute(
        "SELECT id, month_date, imported_at, filename, lines FROM import_snapshots ORDER BY imported_at"
    ).fetchall()
    id_to_index = {row["id"]: i for i, row in enumerate(import_rows)}
    imports = []
    for r in import_rows:
        row = {k: r[k] for k in ("month_date", "imported_at", "filename", "lines")}
        try:
            row["lines"] = json.loads(row["lines"])
        except (json.JSONDecodeError, TypeError):
            row["lines"] = []
        imports.append(row)

    transactions = []
    for r in conn.execute(
        "SELECT account_key, month_date, txn_date, description, amount, type, source, "
        "import_snapshot_id, created_at FROM account_transactions ORDER BY month_date, account_key, txn_date, id"
    ).fetchall():
        row = dict(r)
        import_snapshot_id = row.pop("import_snapshot_id")
        row["import_snapshot_index"] = id_to_index.get(import_snapshot_id) if import_snapshot_id is not None else None
        transactions.append(row)

    return {
        "schema_version": SCHEMA_VERSION,
        "exported_at": datetime.now().isoformat(),
        "accounts": accounts,
        "monthly_snapshots": snapshots,
        "import_snapshots": imports,
        "account_transactions": transactions,
    }


def validate_payload(payload):
    """Validate a backup envelope's shape before it's used to restore the database.

    Manual/defensive validation, consistent with the rest of the codebase
    (no schema validation library).

    Args:
        payload: Parsed JSON backup envelope, as produced by `dump_database`.

    Returns:
        An error string describing the first problem found, or None if the
        payload is well-formed.
    """
    if not isinstance(payload, dict):
        return "Backup file must contain a JSON object."

    for field in ("accounts", "monthly_snapshots", "import_snapshots", "account_transactions"):
        if field not in payload:
            return f"Missing required field: {field}"
        if not isinstance(payload[field], list):
            return f"Field '{field}' must be a list."

    seen_keys = set()
    for acct in payload["accounts"]:
        if not isinstance(acct, dict):
            return "Each account must be an object."
        key = acct.get("key")
        if not isinstance(key, str) or not KEY_RE.match(key):
            return f"Invalid account key: {key!r}"
        if key in seen_keys:
            return f"Duplicate account key: {key}"
        seen_keys.add(key)
        if not acct.get("label"):
            return f"Account '{key}' is missing a label."
        if acct.get("account_type") not in ACCOUNT_TYPES:
            return f"Account '{key}' has invalid account_type: {acct.get('account_type')!r}"

    for snap in payload["monthly_snapshots"]:
        if not isinstance(snap, dict):
            return "Each monthly snapshot must be an object."
        if not isinstance(snap.get("date"), str) or not snap["date"]:
            return "Each monthly snapshot needs a 'date' string."
        for col in snap:
            if col in _BASE_SNAPSHOT_COLS:
                continue
            if not KEY_RE.match(col):
                return f"Invalid monthly_snapshots column name: {col!r}"

    for imp in payload["import_snapshots"]:
        if not isinstance(imp, dict):
            return "Each import snapshot must be an object."
        if not isinstance(imp.get("month_date"), str) or not imp["month_date"]:
            return "Each import snapshot needs a 'month_date' string."
        if not isinstance(imp.get("imported_at"), str) or not imp["imported_at"]:
            return "Each import snapshot needs an 'imported_at' string."
        if not isinstance(imp.get("lines"), list):
            return "Each import snapshot's 'lines' must be a list."

    num_imports = len(payload["import_snapshots"])
    for txn in payload["account_transactions"]:
        if not isinstance(txn, dict):
            return "Each account transaction must be an object."
        key = txn.get("account_key")
        if not isinstance(key, str) or key not in seen_keys:
            return f"Account transaction references unknown account key: {key!r}"
        if not isinstance(txn.get("month_date"), str) or not txn["month_date"]:
            return "Each account transaction needs a 'month_date' string."
        if not isinstance(txn.get("txn_date"), str) or not txn["txn_date"]:
            return "Each account transaction needs a 'txn_date' string."
        if not isinstance(txn.get("amount"), (int, float)):
            return f"Account transaction for '{key}' has a non-numeric amount."
        if txn.get("type") not in TRANSACTION_TYPES:
            return f"Account transaction for '{key}' has invalid type: {txn.get('type')!r}"
        if txn.get("source") not in TRANSACTION_SOURCES:
            return f"Account transaction for '{key}' has invalid source: {txn.get('source')!r}"
        idx = txn.get("import_snapshot_index")
        if txn["source"] == "import":
            if not isinstance(idx, int) or isinstance(idx, bool) or not (0 <= idx < num_imports):
                return f"Account transaction for '{key}' has an invalid import_snapshot_index: {idx!r}"
        elif idx is not None:
            return f"Account transaction for '{key}' has source 'manual' but sets import_snapshot_index."

    return None


def restore_database(conn, payload):
    """Wipe and recreate all 4 tables from a validated backup payload.

    Adds any account-key or snapshot columns present in the payload but
    missing from the freshly created `monthly_snapshots` table via
    `ALTER TABLE`, then inserts all rows, all inside one transaction.

    Args:
        conn: An open sqlite3 connection with `isolation_level=None`
            (autocommit) so the explicit BEGIN below covers the
            DROP/CREATE/ALTER DDL statements too, not just the inserts.
        payload: A backup envelope already checked by `validate_payload`.

    Raises:
        Exception: Any error during the restore rolls back the transaction
            and re-raises, leaving the previous tables intact.
    """
    conn.execute("BEGIN")
    try:
        conn.execute("DROP TABLE IF EXISTS accounts")
        conn.execute("DROP TABLE IF EXISTS monthly_snapshots")
        conn.execute("DROP TABLE IF EXISTS import_snapshots")
        conn.execute("DROP TABLE IF EXISTS account_transactions")
        conn.execute(ACCOUNTS_SCHEMA_SQL)
        conn.execute(MONTHLY_SNAPSHOTS_BASE_SCHEMA_SQL)
        conn.execute(IMPORT_SNAPSHOTS_SCHEMA_SQL)
        conn.execute(ACCOUNT_TRANSACTIONS_SCHEMA_SQL)
        conn.execute(ACCOUNT_TRANSACTIONS_INDEX_SQL)
        conn.execute(ACCOUNT_TRANSACTIONS_IMPORT_INDEX_SQL)

        for acct in payload["accounts"]:
            conn.execute(
                "INSERT INTO accounts (key, label, is_active, sort_order, color, account_type) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    acct["key"],
                    acct["label"],
                    1 if acct.get("is_active") else 0,
                    int(acct.get("sort_order") or 0),
                    acct.get("color") or "#94a3b8",
                    acct["account_type"],
                ),
            )

        existing_cols = set(_BASE_SNAPSHOT_COLS)
        for acct in payload["accounts"]:
            key = acct["key"]
            if key not in existing_cols:
                conn.execute(f'ALTER TABLE monthly_snapshots ADD COLUMN "{key}" REAL')
                existing_cols.add(key)

        for snap in payload["monthly_snapshots"]:
            for col in snap:
                if col not in existing_cols:
                    conn.execute(f'ALTER TABLE monthly_snapshots ADD COLUMN "{col}" REAL')
                    existing_cols.add(col)
            cols = list(snap.keys())
            col_list = ", ".join(f'"{c}"' for c in cols)
            placeholders = ", ".join("?" for _ in cols)
            conn.execute(
                f"INSERT INTO monthly_snapshots ({col_list}) VALUES ({placeholders})",
                [snap[c] for c in cols],
            )

        new_import_ids = []
        for imp in payload["import_snapshots"]:
            cur = conn.execute(
                "INSERT INTO import_snapshots (month_date, imported_at, filename, lines) VALUES (?, ?, ?, ?)",
                (
                    imp["month_date"],
                    imp["imported_at"],
                    imp.get("filename") or "",
                    json.dumps(imp["lines"]),
                ),
            )
            new_import_ids.append(cur.lastrowid)

        for txn in payload["account_transactions"]:
            idx = txn.get("import_snapshot_index")
            import_snapshot_id = new_import_ids[idx] if idx is not None else None
            conn.execute(
                "INSERT INTO account_transactions "
                "(account_key, month_date, txn_date, description, amount, type, source, "
                "import_snapshot_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    txn["account_key"],
                    txn["month_date"],
                    txn["txn_date"],
                    txn.get("description"),
                    txn["amount"],
                    txn["type"],
                    txn["source"],
                    import_snapshot_id,
                    txn.get("created_at") or datetime.now().isoformat(),
                ),
            )

        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
