"""db_backup dump_database / restore_database / validate_payload - full round-trip.

Uses the in-memory, real-schema `memory_conn` fixture for both the source
and (via a second dedicated connection) the restore target, so nothing
here is mocked - only real schema DDL and the real backup/restore functions.
"""

import copy
import json
import sqlite3

import pytest

from db_backup import dump_database, restore_database, validate_payload


def _seed_full_dataset(conn):
    """Seed one account of each of the 5 account types, a snapshot, and both txn sources."""
    for key, label, account_type in [
        ("checking", "Checking", "asset"),
        ("creditcard", "Credit Card", "liability"),
        ("salary", "Salary", "income"),
        ("rent", "Rent", "expense"),
        ("misc_acct", "Misc", "miscellaneous"),
    ]:
        conn.execute(
            "INSERT INTO accounts (key, label, is_active, sort_order, color, account_type) VALUES (?, ?, 1, 0, '#123456', ?)",
            (key, label, account_type),
        )
        conn.execute(f'ALTER TABLE monthly_snapshots ADD COLUMN "{key}" REAL')
    conn.commit()

    conn.execute(
        "INSERT INTO monthly_snapshots (date, net_worth, checking, creditcard, salary, rent) "
        "VALUES ('2024-01-31', 1000.0, 2000.0, 500.0, 5000.0, 1200.0)"
    )
    conn.commit()

    cur = conn.execute(
        "INSERT INTO import_snapshots (month_date, imported_at, filename, lines) VALUES (?, ?, ?, ?)",
        ("2024-01-31", "2024-01-31T00:00:00", "jan.csv", json.dumps([{"desc": "Paycheck", "amount": 5000.0}])),
    )
    import_id = cur.lastrowid
    conn.execute(
        "INSERT INTO account_transactions "
        "(account_key, month_date, txn_date, description, amount, type, source, import_snapshot_id, created_at) "
        "VALUES ('salary', '2024-01-31', '2024-01-15', 'Paycheck', 5000.0, 'delta', 'import', ?, '2024-01-15T00:00:00')",
        (import_id,),
    )
    conn.execute(
        "INSERT INTO account_transactions "
        "(account_key, month_date, txn_date, description, amount, type, source, import_snapshot_id, created_at) "
        "VALUES ('checking', '2024-01-31', '2024-01-20', 'Manual deposit', 200.0, 'delta', 'manual', "
        "NULL, '2024-01-20T00:00:00')"
    )
    conn.commit()


def test_dump_always_validates(memory_conn):
    _seed_full_dataset(memory_conn)
    dump = dump_database(memory_conn)
    assert validate_payload(dump) is None


def test_restore_roundtrip_is_idempotent(memory_conn):
    _seed_full_dataset(memory_conn)
    dump1 = dump_database(memory_conn)

    conn2 = sqlite3.connect(":memory:", isolation_level=None)
    conn2.row_factory = sqlite3.Row
    restore_database(conn2, dump1)
    dump2 = dump_database(conn2)
    conn2.close()

    d1, d2 = copy.deepcopy(dump1), copy.deepcopy(dump2)
    del d1["exported_at"]
    del d2["exported_at"]
    assert d1 == d2


def test_restore_roundtrip_preserves_import_linkage(memory_conn):
    """import_snapshot_index is a positional index, not a raw id - it must survive DROP/recreate."""
    _seed_full_dataset(memory_conn)
    dump1 = dump_database(memory_conn)

    conn2 = sqlite3.connect(":memory:", isolation_level=None)
    conn2.row_factory = sqlite3.Row
    restore_database(conn2, dump1)
    dump2 = dump_database(conn2)
    conn2.close()

    salary_txn = next(t for t in dump2["account_transactions"] if t["account_key"] == "salary")
    assert salary_txn["import_snapshot_index"] is not None
    linked_import = dump2["import_snapshots"][salary_txn["import_snapshot_index"]]
    assert linked_import["filename"] == "jan.csv"

    manual_txn = next(t for t in dump2["account_transactions"] if t["account_key"] == "checking")
    assert manual_txn["import_snapshot_index"] is None


def test_restore_rolls_back_cleanly_on_failure(memory_conn):
    """A payload that slips past validate_payload but fails mid-restore must not corrupt existing data."""
    _seed_full_dataset(memory_conn)
    before_keys = {r["key"] for r in memory_conn.execute("SELECT key FROM accounts")}
    before_txn_count = memory_conn.execute("SELECT COUNT(*) FROM account_transactions").fetchone()[0]

    bad_payload = dump_database(memory_conn)
    del bad_payload["account_transactions"][0]["amount"]  # raises KeyError deep inside restore_database

    memory_conn.isolation_level = None  # restore_database requires autocommit mode for its explicit BEGIN
    with pytest.raises(KeyError):
        restore_database(memory_conn, bad_payload)

    after_keys = {r["key"] for r in memory_conn.execute("SELECT key FROM accounts")}
    after_txn_count = memory_conn.execute("SELECT COUNT(*) FROM account_transactions").fetchone()[0]
    assert after_keys == before_keys
    assert after_txn_count == before_txn_count
