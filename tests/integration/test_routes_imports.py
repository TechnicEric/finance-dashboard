"""routes/imports.py - statement preview (must never write) and saved-import CRUD."""

import io

from balances import recompute_account_balances

CSV_CONTENT = b"Date,Description,Amount\n2024-01-15,Coffee Shop,-4.50\n2024-01-16,Paycheck,1000.00\n"

_TABLES = ["accounts", "monthly_snapshots", "import_snapshots", "account_transactions"]


def _table_counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in _TABLES}


def test_statement_preview_never_writes_to_db(client, db_conn):
    before = _table_counts(db_conn)

    resp = client.post(
        "/api/statement-previews",
        data={"statement": (io.BytesIO(CSV_CONTENT), "statement.csv")},
        content_type="multipart/form-data",
    )
    body = resp.get_json()

    assert resp.status_code == 200
    assert len(body["lines"]) == 2
    after = _table_counts(db_conn)
    assert before == after


def test_statement_preview_no_file(client):
    resp = client.post("/api/statement-previews", data={}, content_type="multipart/form-data")
    assert resp.status_code == 200
    assert resp.get_json()["error"]


def test_statement_preview_wrong_extension(client):
    resp = client.post(
        "/api/statement-previews",
        data={"statement": (io.BytesIO(b"hello"), "statement.txt")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert resp.get_json()["error"]


def test_statement_preview_oversized_file(client):
    big = b"a" * 10_485_761
    resp = client.post(
        "/api/statement-previews",
        data={"statement": (io.BytesIO(big), "big.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert "too large" in resp.get_json()["error"].lower()


def test_statement_preview_csv_no_detectable_columns(client):
    resp = client.post(
        "/api/statement-previews",
        data={"statement": (io.BytesIO(b"foo,bar\n1,2\n"), "statement.csv")},
        content_type="multipart/form-data",
    )
    body = resp.get_json()
    assert body["lines"] == []
    assert body["error"]


def test_statement_preview_csv_header_only_no_rows(client):
    resp = client.post(
        "/api/statement-previews",
        data={"statement": (io.BytesIO(b"Date,Description,Amount\n"), "statement.csv")},
        content_type="multipart/form-data",
    )
    body = resp.get_json()
    assert body["lines"] == []
    assert "No transactions" in body["error"]


def test_create_import_snapshot_invalid_month(client):
    resp = client.post("/api/import-snapshots", json={"month": "garbage", "lines": []})
    assert resp.status_code == 400


def test_create_import_snapshot_lines_not_a_list(client):
    resp = client.post("/api/import-snapshots", json={"month": "2024-01", "lines": "nope"})
    assert resp.status_code == 400


def test_create_import_snapshot_skips_invalid_lines(client, db_conn):
    lines = [
        {"desc": "Coffee", "amount": 5.0, "account_key": "checking"},
        {"desc": "Skip me", "amount": 10.0, "account_key": "__skip__"},
        {"desc": "Unknown acct", "amount": 20.0, "account_key": "not_real"},
        {"desc": "No amount", "amount": None, "account_key": "checking"},
    ]
    resp = client.post("/api/import-snapshots", json={"month": "2024-01", "filename": "jan.csv", "lines": lines})
    body = resp.get_json()

    assert resp.status_code == 200
    assert body["ok"] is True
    assert body["updated_balances"] == {"checking": 5.0}
    count = db_conn.execute("SELECT COUNT(*) FROM account_transactions").fetchone()[0]
    assert count == 1  # only the one valid, assigned line


def test_create_import_snapshot_absolute_type_ignores_prior_balance(client, db_conn):
    """A line saved with type='absolute' sets the balance outright, not on top of last month's."""
    client.post("/api/months/2024-01/transactions", json={"account_key": "checking", "type": "delta", "amount": "500"})

    lines = [{"desc": "Ending balance", "amount": 250.0, "account_key": "checking", "type": "absolute"}]
    resp = client.post("/api/import-snapshots", json={"month": "2024-02", "filename": "feb.csv", "lines": lines})
    body = resp.get_json()

    assert resp.status_code == 200
    assert body["updated_balances"]["checking"] == 250.0  # not 500 + 250
    row = db_conn.execute("SELECT type FROM account_transactions WHERE month_date = '2024-02-29'").fetchone()
    assert row["type"] == "absolute"


def test_create_import_snapshot_defaults_to_delta_type(client, db_conn):
    lines = [{"desc": "Coffee", "amount": 5.0, "account_key": "checking"}]
    client.post("/api/import-snapshots", json={"month": "2024-01", "filename": "jan.csv", "lines": lines})
    row = db_conn.execute("SELECT type FROM account_transactions").fetchone()
    assert row["type"] == "delta"


def test_get_import_snapshots_linked_flag(client):
    lines = [{"desc": "Coffee", "amount": 5.0, "account_key": "checking"}]
    client.post("/api/import-snapshots", json={"month": "2024-01", "filename": "jan.csv", "lines": lines})

    resp = client.get("/api/import-snapshots?date=2024-01")
    body = resp.get_json()
    assert len(body) == 1
    assert body[0]["linked"] is True


def test_delete_import_snapshot_not_found(client):
    resp = client.delete("/api/import-snapshots/99999")
    assert resp.status_code == 404


def test_delete_import_snapshot_matches_from_scratch_replay(client, db_conn):
    """Deleting an import must fully re-replay, never naively subtract the removed amount."""
    client.post("/api/months/2024-01/transactions", json={"account_key": "checking", "type": "delta", "amount": "100"})
    lines = [{"desc": "Coffee", "amount": 5.0, "account_key": "checking"}]
    client.post("/api/import-snapshots", json={"month": "2024-01", "filename": "jan.csv", "lines": lines})

    snapshot_id = client.get("/api/import-snapshots?date=2024-01").get_json()[0]["id"]
    del_resp = client.delete(f"/api/import-snapshots/{snapshot_id}")
    body = del_resp.get_json()
    assert del_resp.status_code == 200

    recompute_account_balances(db_conn, "checking", from_month_date=None)
    db_conn.commit()
    expected = db_conn.execute("SELECT checking FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()[
        "checking"
    ]
    assert body["updated_balances"]["checking"] == expected
    assert expected == 100.0  # the manual +100 survives; the deleted +5 import line does not
