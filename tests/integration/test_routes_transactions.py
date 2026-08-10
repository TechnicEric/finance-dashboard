"""routes/transactions.py - the /api/months/* and /api/transactions/* JSON APIs."""


def test_get_month_invalid_format(client):
    resp = client.get("/api/months/not-a-month")
    assert resp.get_json() == {"exists": False}


def test_get_month_no_snapshot(client):
    resp = client.get("/api/months/2024-01")
    assert resp.get_json() == {"exists": False}


def test_get_month_with_data(client, db_conn):
    db_conn.execute("INSERT INTO monthly_snapshots (date, net_worth) VALUES ('2024-01-31', 100.0)")
    db_conn.commit()
    resp = client.get("/api/months/2024-01")
    body = resp.get_json()
    assert body["exists"] is True
    assert body["data"]["net_worth"] == 100.0


def test_delete_month_invalid_format(client):
    resp = client.delete("/api/months/garbage")
    assert resp.status_code == 400
    assert resp.get_json()["ok"] is False


def test_delete_month_cascades_recompute_from_next_surviving_month(client, db_conn):
    client.post("/api/months/2024-01/transactions", json={"account_key": "checking", "type": "delta", "amount": "500"})
    client.post("/api/months/2024-02/transactions", json={"account_key": "checking", "type": "delta", "amount": "100"})
    client.post("/api/months/2024-03/transactions", json={"account_key": "checking", "type": "delta", "amount": "50"})

    resp = client.delete("/api/months/2024-02")
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True}

    assert db_conn.execute("SELECT * FROM monthly_snapshots WHERE date = '2024-02-29'").fetchone() is None
    mar = db_conn.execute("SELECT checking FROM monthly_snapshots WHERE date = '2024-03-31'").fetchone()
    # Feb's contribution (+100) is gone entirely; March now carries forward from Jan (500) + its own +50.
    assert mar["checking"] == 550.0


def test_get_month_transactions_for_invalid_month_is_empty(client):
    resp = client.get("/api/months/garbage/transactions")
    assert resp.get_json() == []


def test_post_transaction_unknown_account(client):
    resp = client.post("/api/months/2024-01/transactions", json={"account_key": "nope", "amount": "100"})
    assert resp.status_code == 400


def test_post_transaction_invalid_type(client):
    resp = client.post(
        "/api/months/2024-01/transactions", json={"account_key": "checking", "type": "bogus", "amount": "100"}
    )
    assert resp.status_code == 400


def test_post_transaction_invalid_amount(client):
    resp = client.post("/api/months/2024-01/transactions", json={"account_key": "checking", "amount": "not-a-number"})
    assert resp.status_code == 400


def test_post_transaction_success_auto_creates_month(client, db_conn):
    resp = client.post(
        "/api/months/2024-01/transactions", json={"account_key": "checking", "type": "delta", "amount": "500"}
    )
    body = resp.get_json()
    assert resp.status_code == 200
    assert body["ok"] is True
    assert body["updated_balance"] == 500.0
    assert db_conn.execute("SELECT * FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone() is not None


def test_patch_transaction_not_found(client):
    resp = client.patch("/api/transactions/99999", json={"amount": "10"})
    assert resp.status_code == 404


def test_patch_transaction_rejects_import_sourced(client, db_conn):
    cur = db_conn.execute(
        "INSERT INTO import_snapshots (month_date, imported_at, filename, lines) "
        "VALUES ('2024-01-31', '2024-01-31T00:00:00', 'jan.csv', '[]')"
    )
    import_id = cur.lastrowid
    db_conn.execute("INSERT INTO monthly_snapshots (date) VALUES ('2024-01-31')")
    cur2 = db_conn.execute(
        "INSERT INTO account_transactions "
        "(account_key, month_date, txn_date, description, amount, type, source, import_snapshot_id, created_at) "
        "VALUES ('checking', '2024-01-31', '2024-01-15', NULL, 100.0, 'delta', 'import', ?, datetime('now'))",
        (import_id,),
    )
    db_conn.commit()
    txn_id = cur2.lastrowid

    resp = client.patch(f"/api/transactions/{txn_id}", json={"amount": "200"})
    assert resp.status_code == 400
    assert "Import-sourced" in resp.get_json()["error"]


def test_patch_transaction_invalid_type(client):
    post_resp = client.post(
        "/api/months/2024-01/transactions", json={"account_key": "checking", "type": "delta", "amount": "500"}
    )
    txn_id = post_resp.get_json()["transaction"]["id"]
    resp = client.patch(f"/api/transactions/{txn_id}", json={"type": "bogus"})
    assert resp.status_code == 400


def test_patch_transaction_invalid_amount(client):
    post_resp = client.post(
        "/api/months/2024-01/transactions", json={"account_key": "checking", "type": "delta", "amount": "500"}
    )
    txn_id = post_resp.get_json()["transaction"]["id"]
    resp = client.patch(f"/api/transactions/{txn_id}", json={"amount": "not-a-number"})
    assert resp.status_code == 400


def test_patch_transaction_success(client):
    post_resp = client.post(
        "/api/months/2024-01/transactions", json={"account_key": "checking", "type": "delta", "amount": "500"}
    )
    txn_id = post_resp.get_json()["transaction"]["id"]

    resp = client.patch(f"/api/transactions/{txn_id}", json={"amount": "600"})
    body = resp.get_json()
    assert resp.status_code == 200
    assert body["updated_balance"] == 600.0


def test_delete_transaction_not_found(client):
    resp = client.delete("/api/transactions/99999")
    assert resp.status_code == 404


def test_delete_transaction_rejects_import_sourced(client, db_conn):
    cur = db_conn.execute(
        "INSERT INTO import_snapshots (month_date, imported_at, filename, lines) "
        "VALUES ('2024-01-31', '2024-01-31T00:00:00', 'jan.csv', '[]')"
    )
    import_id = cur.lastrowid
    db_conn.execute("INSERT INTO monthly_snapshots (date) VALUES ('2024-01-31')")
    cur2 = db_conn.execute(
        "INSERT INTO account_transactions "
        "(account_key, month_date, txn_date, description, amount, type, source, import_snapshot_id, created_at) "
        "VALUES ('checking', '2024-01-31', '2024-01-15', NULL, 100.0, 'delta', 'import', ?, datetime('now'))",
        (import_id,),
    )
    db_conn.commit()
    txn_id = cur2.lastrowid

    resp = client.delete(f"/api/transactions/{txn_id}")
    assert resp.status_code == 400
    assert "Import-sourced" in resp.get_json()["error"]


def test_delete_transaction_success(client):
    post_resp = client.post(
        "/api/months/2024-01/transactions", json={"account_key": "checking", "type": "delta", "amount": "500"}
    )
    txn_id = post_resp.get_json()["transaction"]["id"]

    resp = client.delete(f"/api/transactions/{txn_id}")
    body = resp.get_json()
    assert resp.status_code == 200
    assert body["updated_balance"] == 0.0
