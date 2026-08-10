"""db.init_db - regression test for default seeded accounts working out of the box.

Previously, init_db() inserted the 8 default accounts into `accounts` but
never added their columns to `monthly_snapshots`, so the very first
transaction posted against any of them raised `sqlite3.OperationalError:
no such column` (a 500) - a bug this test pins as fixed.
"""

from db_backup import SEED_ACCOUNTS


def test_fresh_db_has_columns_for_every_seeded_account(app, db_conn):
    cols = {c[1] for c in db_conn.execute("PRAGMA table_info(monthly_snapshots)").fetchall()}
    assert set(SEED_ACCOUNTS) <= cols


def test_can_post_a_transaction_against_a_default_seeded_account_immediately(client):
    resp = client.post(
        "/api/months/2024-01/transactions",
        json={"account_key": "checking", "type": "delta", "amount": "500"},
    )
    body = resp.get_json()
    assert resp.status_code == 200
    assert body["ok"] is True
    assert body["updated_balance"] == 500.0
