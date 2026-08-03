"""Derives and caches account balances from account_transactions.

`account_transactions` (schema in db_backup.py) is the source of truth for
every account's balance: each row is either a `delta` (add/subtract a
change) or `absolute` (set the balance to this value) entry. An account's
balance for a given recorded month is computed by replaying that account's
transactions for the month on top of the previous recorded month's ending
balance. `monthly_snapshots`' per-account columns are a cache of this
computation - the functions below are the only place those columns are
written; nothing else should ever write to them directly.
"""

import re


def evaluate_formula(s):
    """Sum a simple "+"/"-" chained-amount formula like "100+50-20", or return None."""
    s = s.strip().replace("$", "").replace(",", "").replace(" ", "")
    if not re.match(r"^[+\-]?\d+(\.\d+)?([+\-]\d+(\.\d+)?)*$", s):
        return None
    tokens = re.findall(r"[+\-]?\d+(?:\.\d+)?", s)
    return sum(float(t) for t in tokens) if tokens else None


def parse_amount(raw):
    """Parse a user-submitted amount as a formula or plain currency string, or return None."""
    val = (raw or "").strip()
    if not val:
        return None
    result = evaluate_formula(val)
    if result is not None:
        return result
    val = val.replace("$", "").replace(",", "")
    try:
        return float(val)
    except ValueError:
        return None


def recompute_account_balances(conn, account_key, from_month_date=None):
    """Replay account_key's transactions forward and rewrite cached monthly_snapshots values.

    Asset/liability accounts are running balances: each month starts from
    the previous month's cached ending balance. Income/expense/miscellaneous
    accounts represent that single month's flow, not a cumulative balance
    (e.g. "salary" is this month's paycheck, not all paychecks ever), so
    each of their months always starts its replay at 0.0 regardless of what
    came before.

    Recomputes every monthly_snapshots row with date >= from_month_date (or
    every row if from_month_date is None). Also refreshes net_worth for
    every month touched. Does not commit - the caller owns the transaction.

    Args:
        conn: An open sqlite3 connection.
        account_key: The account whose balances should be recomputed.
        from_month_date: Recompute forward from this date (inclusive), or
            every recorded month if None.
    """
    acct = conn.execute("SELECT account_type FROM accounts WHERE key = ?", (account_key,)).fetchone()
    carries_forward = acct is not None and acct["account_type"] in ("asset", "liability")

    if from_month_date is not None:
        month_rows = conn.execute(
            "SELECT date FROM monthly_snapshots WHERE date >= ? ORDER BY date", (from_month_date,)
        ).fetchall()
        if carries_forward:
            prior = conn.execute(
                f'SELECT "{account_key}" FROM monthly_snapshots WHERE date < ? ORDER BY date DESC LIMIT 1',
                (from_month_date,),
            ).fetchone()
            running = prior[0] if prior and prior[0] is not None else 0.0
        else:
            running = 0.0
    else:
        month_rows = conn.execute("SELECT date FROM monthly_snapshots ORDER BY date").fetchall()
        running = 0.0

    touched_dates = []
    for row in month_rows:
        month_date = row[0]
        if not carries_forward:
            running = 0.0
        txns = conn.execute(
            "SELECT type, amount FROM account_transactions WHERE account_key = ? AND month_date = ? "
            "ORDER BY txn_date, id",
            (account_key, month_date),
        ).fetchall()
        for txn in txns:
            if txn["type"] == "absolute":
                running = txn["amount"]
            else:
                running += txn["amount"]
        running = round(max(0.0, running), 2)
        conn.execute(f'UPDATE monthly_snapshots SET "{account_key}" = ? WHERE date = ?', (running, month_date))
        touched_dates.append(month_date)

    recompute_net_worth(conn, touched_dates or None)


def recompute_net_worth(conn, dates=None):
    """Re-sum cached asset/liability balance columns into monthly_snapshots.net_worth.

    Does not replay any transactions - just re-sums whatever's currently
    cached in each asset/liability account's column. Does not commit - the
    caller owns the transaction.

    Args:
        conn: An open sqlite3 connection.
        dates: Month dates to refresh, or every recorded month if None.
    """
    accounts = conn.execute("SELECT key, account_type FROM accounts").fetchall()
    asset_keys = [a["key"] for a in accounts if a["account_type"] == "asset"]
    liability_keys = [a["key"] for a in accounts if a["account_type"] == "liability"]

    if dates is None:
        dates = [r[0] for r in conn.execute("SELECT date FROM monthly_snapshots ORDER BY date").fetchall()]

    for month_date in dates:
        row = conn.execute("SELECT * FROM monthly_snapshots WHERE date = ?", (month_date,)).fetchone()
        if row is None:
            continue
        row = dict(row)
        asset_total = sum(row.get(k) or 0 for k in asset_keys)
        liability_total = sum(row.get(k) or 0 for k in liability_keys)
        net = asset_total - liability_total
        net_worth = round(net, 2) if (asset_total or liability_total) else None
        conn.execute("UPDATE monthly_snapshots SET net_worth = ? WHERE date = ?", (net_worth, month_date))
