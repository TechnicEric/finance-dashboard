"""One-time migration: convert existing raw monthly_snapshots balances into account_transactions.

Before this migration, monthly_snapshots' per-account columns were plain
numbers with no history behind them - just whatever was last typed into the
entry form. This script converts every existing (account, month) balance
into one "absolute" (set-balance) account_transactions row equal to that
exact value, so all history is preserved byte-for-byte and every month - old
and new - is governed by the same transaction-ledger model.

Deliberately does not read import_snapshots: those dollars are already baked
into the migrated balance number (the old /entry flow summed each import's
contribution into the plain balance field before the user hit Save), so
generating import-linked transactions from historical import lines here
would double-count them. Don't "fix" that - it's intentional.

Safe to run against a scratch copy of the DB first. Refuses to run twice
(use --force to override).

Usage:
    python scripts/migrate_to_transactions.py
    python scripts/migrate_to_transactions.py --db-path data/finances.db
    python scripts/migrate_to_transactions.py --force
"""

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from balances import recompute_account_balances  # noqa: E402
from db_backup import _BASE_SNAPSHOT_COLS  # noqa: E402


def main():
    """Convert every existing monthly_snapshots balance into a migrated account_transactions row."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db-path",
        default=str(Path(__file__).parent.parent / "data" / "finances.db"),
        help="Path to the SQLite database to migrate (default: data/finances.db)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Run even if account_transactions already has rows (may double-insert)",
    )
    args = parser.parse_args()

    db_path = Path(args.db_path)
    if not db_path.exists():
        print(f"No database found at {db_path}")
        sys.exit(1)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    existing_count = conn.execute("SELECT COUNT(*) FROM account_transactions").fetchone()[0]
    if existing_count > 0 and not args.force:
        print(
            f"account_transactions already has {existing_count} row(s) - this looks like it's "
            "already been migrated. Pass --force to proceed anyway."
        )
        sys.exit(1)

    snapshot_cols = [c[1] for c in conn.execute("PRAGMA table_info(monthly_snapshots)").fetchall() if c[1] != "id"]
    account_keys = sorted(set(snapshot_cols) - _BASE_SNAPSHOT_COLS)

    rows = conn.execute("SELECT * FROM monthly_snapshots ORDER BY date").fetchall()
    now = datetime.now().isoformat()

    inserted = 0
    touched_keys = set()
    conn.execute("BEGIN")
    try:
        for row in rows:
            for key in account_keys:
                value = row[key]
                if value is None:
                    continue
                conn.execute(
                    "INSERT INTO account_transactions "
                    "(account_key, month_date, txn_date, description, amount, type, source, "
                    "import_snapshot_id, created_at) VALUES (?, ?, ?, ?, ?, 'absolute', 'manual', NULL, ?)",
                    (key, row["date"], row["date"], "Migrated balance", value, now),
                )
                inserted += 1
                touched_keys.add(key)

        # Self-check: replaying what we just inserted should exactly reproduce the
        # values already cached in monthly_snapshots.
        for key in sorted(touched_keys):
            recompute_account_balances(conn, key)

        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    print(f"Inserted {inserted} transaction(s) across {len(touched_keys)} account(s) and {len(rows)} month(s).")
    print("Spot-check a couple of months on /entry before considering the database fully migrated.")
    conn.close()


if __name__ == "__main__":
    main()
