"""balances.recompute_account_balances / recompute_net_worth - the money-math core.

Each test pins one specific, easy-to-miss behavior discovered by reading the
implementation, using an in-memory, real-schema connection (`memory_conn`)
rather than mocking any of the business logic itself.
"""

from balances import recompute_account_balances, recompute_net_worth


def test_floor_at_zero(memory_conn, seed_account, seed_month, add_txn):
    seed_account(memory_conn, "checking", "asset")
    seed_month(memory_conn, "2024-01-31")
    add_txn(memory_conn, "checking", "2024-01-31", "2024-01-15", -500.0)

    recompute_account_balances(memory_conn, "checking")

    row = memory_conn.execute("SELECT checking FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    assert row["checking"] == 0.0


def test_rounds_to_two_decimals(memory_conn, seed_account, seed_month, add_txn):
    seed_account(memory_conn, "checking", "asset")
    seed_month(memory_conn, "2024-01-31")
    for _ in range(3):
        add_txn(memory_conn, "checking", "2024-01-31", "2024-01-15", 33.331)

    recompute_account_balances(memory_conn, "checking")

    row = memory_conn.execute("SELECT checking FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    assert row["checking"] == 99.99


def test_asset_carries_forward_with_no_activity(memory_conn, seed_account, seed_month, add_txn):
    seed_account(memory_conn, "checking", "asset")
    seed_month(memory_conn, "2024-01-31")
    seed_month(memory_conn, "2024-02-29")
    add_txn(memory_conn, "checking", "2024-01-31", "2024-01-15", 500.0)

    recompute_account_balances(memory_conn, "checking")

    row = memory_conn.execute("SELECT checking FROM monthly_snapshots WHERE date = '2024-02-29'").fetchone()
    assert row["checking"] == 500.0


def test_flow_account_resets_every_month(memory_conn, seed_account, seed_month, add_txn):
    seed_account(memory_conn, "salary", "income")
    seed_month(memory_conn, "2024-01-31")
    seed_month(memory_conn, "2024-02-29")
    add_txn(memory_conn, "salary", "2024-01-31", "2024-01-15", 5000.0)

    recompute_account_balances(memory_conn, "salary")

    jan = memory_conn.execute("SELECT salary FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    feb = memory_conn.execute("SELECT salary FROM monthly_snapshots WHERE date = '2024-02-29'").fetchone()
    assert jan["salary"] == 5000.0
    assert feb["salary"] == 0.0


def test_incremental_recompute_seeds_from_prior_month(memory_conn, seed_account, seed_month, add_txn):
    seed_account(memory_conn, "checking", "asset")
    for d in ("2024-01-31", "2024-02-29", "2024-03-31"):
        seed_month(memory_conn, d)
    add_txn(memory_conn, "checking", "2024-01-31", "2024-01-15", 500.0)
    recompute_account_balances(memory_conn, "checking")  # full replay: seeds Jan/Feb/Mar all at 500

    add_txn(memory_conn, "checking", "2024-03-31", "2024-03-10", 100.0)
    recompute_account_balances(memory_conn, "checking", from_month_date="2024-03-31")

    mar = memory_conn.execute("SELECT checking FROM monthly_snapshots WHERE date = '2024-03-31'").fetchone()
    assert mar["checking"] == 600.0  # 500 carried in from Feb + the new 100


def test_full_replay_ignores_stale_cached_value(memory_conn, seed_account, seed_month):
    seed_account(memory_conn, "checking", "asset")
    seed_month(memory_conn, "2024-01-31")
    # Simulate a stale/corrupted cache with no backing transactions.
    memory_conn.execute("UPDATE monthly_snapshots SET checking = 999.0 WHERE date = '2024-01-31'")
    memory_conn.commit()

    recompute_account_balances(memory_conn, "checking", from_month_date=None)

    row = memory_conn.execute("SELECT checking FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    assert row["checking"] == 0.0


def test_transactions_replay_in_txn_date_order_not_insertion_order(memory_conn, seed_account, seed_month, add_txn):
    seed_account(memory_conn, "checking", "asset")
    seed_month(memory_conn, "2024-01-31")
    # Inserted first (lower id) but dated *later* in the month.
    add_txn(memory_conn, "checking", "2024-01-31", "2024-01-20", 1000.0, type_="absolute")
    # Inserted second (higher id) but dated *earlier* in the month.
    add_txn(memory_conn, "checking", "2024-01-31", "2024-01-10", 50.0, type_="delta")

    recompute_account_balances(memory_conn, "checking")

    row = memory_conn.execute("SELECT checking FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    # Date order applies the delta (01-10) first, then the absolute (01-20) overwrites it.
    # Insertion order would have given 1000 + 50 = 1050 instead.
    assert row["checking"] == 1000.0


def test_absolute_overwrites_delta_adds(memory_conn, seed_account, seed_month, add_txn):
    seed_account(memory_conn, "checking", "asset")
    seed_month(memory_conn, "2024-01-31")
    add_txn(memory_conn, "checking", "2024-01-31", "2024-01-05", 100.0, type_="delta")
    add_txn(memory_conn, "checking", "2024-01-31", "2024-01-10", 50.0, type_="delta")
    add_txn(memory_conn, "checking", "2024-01-31", "2024-01-15", 777.0, type_="absolute")

    recompute_account_balances(memory_conn, "checking")

    row = memory_conn.execute("SELECT checking FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    assert row["checking"] == 777.0


def test_recompute_with_out_of_range_from_date_still_refreshes_net_worth(
    memory_conn, seed_account, seed_month, add_txn
):
    """touched_dates ends up empty when from_month_date is past every existing month, but
    `touched_dates or None` then falls back to a FULL net_worth recompute rather than a no-op.
    """
    seed_account(memory_conn, "checking", "asset")
    seed_month(memory_conn, "2024-01-31")
    add_txn(memory_conn, "checking", "2024-01-31", "2024-01-15", 500.0)
    recompute_account_balances(memory_conn, "checking")
    assert (
        memory_conn.execute("SELECT net_worth FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()["net_worth"]
        == 500.0
    )

    # Corrupt net_worth directly, then trigger a recompute whose own from_month_date
    # matches zero monthly_snapshots rows.
    memory_conn.execute("UPDATE monthly_snapshots SET net_worth = -1 WHERE date = '2024-01-31'")
    memory_conn.commit()
    recompute_account_balances(memory_conn, "checking", from_month_date="2099-01-31")

    row = memory_conn.execute("SELECT net_worth FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    assert row["net_worth"] == 500.0  # recomputed, not left at -1 - proving this wasn't a no-op


def test_orphaned_transaction_with_no_matching_snapshot_row_is_invisible(memory_conn, seed_account, add_txn):
    seed_account(memory_conn, "checking", "asset")
    # Deliberately no seed_month call for this date.
    add_txn(memory_conn, "checking", "2024-05-31", "2024-05-15", 500.0)

    recompute_account_balances(memory_conn, "checking")

    row = memory_conn.execute("SELECT * FROM monthly_snapshots WHERE date = '2024-05-31'").fetchone()
    assert row is None  # the transaction was never replayed anywhere


def test_net_worth_is_none_not_zero_when_all_contributions_are_zero(memory_conn, seed_account, seed_month):
    seed_account(memory_conn, "checking", "asset")
    seed_month(memory_conn, "2024-01-31")

    recompute_net_worth(memory_conn, dates=None)

    row = memory_conn.execute("SELECT checking, net_worth FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    assert row["checking"] is None
    assert row["net_worth"] is None


def test_net_worth_stays_none_even_with_an_explicit_zero_balance(memory_conn, seed_account, seed_month):
    seed_account(memory_conn, "checking", "asset")
    seed_month(memory_conn, "2024-01-31")

    recompute_account_balances(memory_conn, "checking")  # no transactions -> writes an explicit 0.0

    row = memory_conn.execute("SELECT checking, net_worth FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    assert row["checking"] == 0.0
    assert row["net_worth"] is None


def test_account_type_change_does_not_retroactively_recompute_its_own_cache(
    memory_conn, seed_account, seed_month, add_txn
):
    seed_account(memory_conn, "rent", "expense")
    seed_month(memory_conn, "2024-01-31")
    add_txn(memory_conn, "rent", "2024-01-31", "2024-01-01", 1200.0)
    recompute_account_balances(memory_conn, "rent")
    assert (
        memory_conn.execute("SELECT rent FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()["rent"] == 1200.0
    )

    # Mirrors what routes/accounts.py::update_account actually does on a type change:
    # only recompute_net_worth, never recompute_account_balances.
    memory_conn.execute("UPDATE accounts SET account_type = 'asset' WHERE key = 'rent'")
    memory_conn.commit()
    recompute_net_worth(memory_conn, dates=None)

    row = memory_conn.execute("SELECT rent, net_worth FROM monthly_snapshots WHERE date = '2024-01-31'").fetchone()
    assert row["rent"] == 1200.0  # unchanged - still computed under the old flow semantics
    assert row["net_worth"] == 1200.0  # but now counted as an asset in net_worth
