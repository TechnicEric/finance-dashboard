"""routes/backups.py - CSV export and full-database JSON backup/restore.

The restore test doubles as a regression test for the Phase 0 fix: this
route used to do `from db import DB_PATH`, binding a stale path at import
time that a per-test `create_app(db_path=...)` override couldn't reach.
"""

import io
import json

import db as db_module
from db_backup import dump_database


def test_export_empty_db_still_200(client):
    resp = client.get("/export")
    assert resp.status_code == 200
    assert resp.mimetype == "text/csv"


def test_export_with_data(client, db_conn):
    db_conn.execute("INSERT INTO monthly_snapshots (date, net_worth) VALUES ('2024-01-31', 100.0)")
    db_conn.commit()
    resp = client.get("/export")
    body = resp.get_data(as_text=True)
    assert "2024-01-31" in body
    assert "100.0" in body


def test_get_backup_json_dump(client, db_conn):
    db_conn.execute("INSERT INTO monthly_snapshots (date, net_worth) VALUES ('2024-01-31', 100.0)")
    db_conn.commit()
    resp = client.get("/backups")
    assert resp.status_code == 200
    payload = json.loads(resp.get_data(as_text=True))
    assert payload["monthly_snapshots"][0]["date"] == "2024-01-31"


def test_restore_no_file(client):
    resp = client.post("/backups/restore", data={}, content_type="multipart/form-data")
    assert b"Please upload a .json backup file" in resp.data


def test_restore_wrong_extension(client):
    resp = client.post(
        "/backups/restore",
        data={"backup_file": (io.BytesIO(b"{}"), "backup.txt")},
        content_type="multipart/form-data",
    )
    assert b"Please upload a .json backup file" in resp.data


def test_restore_invalid_json(client):
    resp = client.post(
        "/backups/restore",
        data={"backup_file": (io.BytesIO(b"not json"), "backup.json")},
        content_type="multipart/form-data",
    )
    assert b"isn&#39;t valid JSON" in resp.data or b"isn't valid JSON" in resp.data


def test_restore_fails_validation(client):
    resp = client.post(
        "/backups/restore",
        data={"backup_file": (io.BytesIO(b'{"accounts": "not a list"}'), "backup.json")},
        content_type="multipart/form-data",
    )
    assert b"Invalid backup file" in resp.data


def test_restore_success_writes_to_the_isolated_test_db(client, db_conn):
    """Regression test: restore must land in this test's temp DB, not a stale path."""
    dump = dump_database(db_conn)
    dump["monthly_snapshots"].append({"date": "2030-01-31", "net_worth": 42.0})

    resp = client.post(
        "/backups/restore",
        data={"backup_file": (io.BytesIO(json.dumps(dump).encode()), "backup.json")},
        content_type="multipart/form-data",
    )
    assert b"Backup restored successfully" in resp.data

    row = db_conn.execute("SELECT net_worth FROM monthly_snapshots WHERE date = '2030-01-31'").fetchone()
    assert row is not None
    assert row["net_worth"] == 42.0


def test_make_pre_import_backup_created_on_restore(client, db_conn):
    dump = dump_database(db_conn)
    client.post(
        "/backups/restore",
        data={"backup_file": (io.BytesIO(json.dumps(dump).encode()), "backup.json")},
        content_type="multipart/form-data",
    )
    backup_dir = db_module.DB_PATH.parent / "backups"
    assert backup_dir.exists()
    assert any(f.name.endswith(".db") for f in backup_dir.iterdir())
