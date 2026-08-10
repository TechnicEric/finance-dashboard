"""PATCH/DELETE /api/accounts/<key> - routes/accounts.py's account CRUD API."""

from balances import recompute_account_balances


def test_patch_label_success(client, db_conn):
    resp = client.patch("/api/accounts/checking", json={"label": "My Checking"})
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True}
    row = db_conn.execute("SELECT label FROM accounts WHERE key = 'checking'").fetchone()
    assert row["label"] == "My Checking"


def test_patch_label_empty_is_rejected(client):
    resp = client.patch("/api/accounts/checking", json={"label": "   "})
    assert resp.status_code == 400
    assert resp.get_json()["ok"] is False


def test_patch_account_type_invalid_is_rejected(client):
    resp = client.patch("/api/accounts/checking", json={"account_type": "not_a_type"})
    assert resp.status_code == 400


def test_patch_account_type_change_triggers_net_worth_recompute(client, db_conn):
    db_conn.execute("INSERT INTO monthly_snapshots (date) VALUES ('2024-01-31')")
    db_conn.execute(
        "INSERT INTO account_transactions "
        "(account_key, month_date, txn_date, description, amount, type, source, import_snapshot_id, created_at) "
        "VALUES ('checking', '2024-01-31', '2024-01-15', NULL, 500.0, 'delta', 'manual', NULL, datetime('now'))"
    )
    db_conn.commit()
    recompute_account_balances(db_conn, "checking")
    db_conn.commit()
    before = db_conn.execute("SELECT net_worth FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    assert before["net_worth"] == 500.0

    resp = client.patch("/api/accounts/checking", json={"account_type": "liability"})
    assert resp.status_code == 200

    after = db_conn.execute("SELECT checking, net_worth FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    assert after["checking"] == 500.0  # the account's own cached value is untouched
    assert after["net_worth"] == -500.0  # but now subtracted as a liability


def test_patch_is_active(client, db_conn):
    resp = client.patch("/api/accounts/checking", json={"is_active": False})
    assert resp.status_code == 200
    row = db_conn.execute("SELECT is_active FROM accounts WHERE key = 'checking'").fetchone()
    assert row["is_active"] == 0


def test_patch_unknown_key_is_a_silent_no_op(client):
    """A blind UPDATE ... WHERE key=? on a nonexistent key still reports ok:true."""
    resp = client.patch("/api/accounts/does_not_exist", json={"label": "New Label"})
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True}


def test_delete_invalid_key_format(client):
    resp = client.delete("/api/accounts/InvalidKey")
    assert resp.status_code == 400


def test_delete_unknown_key_404(client):
    resp = client.delete("/api/accounts/doesnotexist")
    assert resp.status_code == 404


def test_delete_removes_account_column_and_transactions(client, db_conn):
    db_conn.execute("INSERT INTO monthly_snapshots (date) VALUES ('2024-01-31')")
    db_conn.execute(
        "INSERT INTO account_transactions "
        "(account_key, month_date, txn_date, description, amount, type, source, import_snapshot_id, created_at) "
        "VALUES ('checking', '2024-01-31', '2024-01-15', NULL, 500.0, 'delta', 'manual', NULL, datetime('now'))"
    )
    db_conn.commit()

    resp = client.delete("/api/accounts/checking")
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True}

    cols = {c[1] for c in db_conn.execute("PRAGMA table_info(monthly_snapshots)").fetchall()}
    assert "checking" not in cols
    remaining_txns = db_conn.execute(
        "SELECT COUNT(*) FROM account_transactions WHERE account_key = 'checking'"
    ).fetchone()[0]
    assert remaining_txns == 0
    assert db_conn.execute("SELECT id FROM accounts WHERE key = 'checking'").fetchone() is None
