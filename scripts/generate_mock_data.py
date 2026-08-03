"""Generate a realistic, reproducible mock dataset for the finance dashboard.

Produces the same JSON envelope shape as db_backup.dump_database(), so the
output can be loaded through the app's "Restore from Backup" UI
(/backup/import) or materialized directly into a SQLite file with
--load-into. Safe to run against a scratch path any time -- it never touches
the real data/finances.db unless you explicitly point --load-into at it.

Usage:
    python scripts/generate_mock_data.py
    python scripts/generate_mock_data.py --months 36 --seed 7
    python scripts/generate_mock_data.py --load-into data/finances.mock.db
"""

import argparse
import json
import random
import sqlite3
import sys
from calendar import monthrange
from datetime import datetime
from pathlib import Path

from dateutil.relativedelta import relativedelta  # type: ignore

sys.path.insert(0, str(Path(__file__).parent.parent))

from balances import recompute_account_balances  # noqa: E402
from db_backup import (  # noqa: E402
    ACCOUNT_TRANSACTIONS_SCHEMA_SQL,
    ACCOUNTS_SCHEMA_SQL,
    EXTRA_COLORS,
    IMPORT_SNAPSHOTS_SCHEMA_SQL,
    MONTHLY_SNAPSHOTS_BASE_SCHEMA_SQL,
    SCHEMA_VERSION,
    SEED_COLORS,
    SEED_LABELS,
    restore_database,
    validate_payload,
)

SEED_ASSET_KEYS = ["checking", "saving", "k401", "roth", "hsa"]
EXTRA_ASSET_KEYS = ["property"]
ASSET_KEYS = SEED_ASSET_KEYS + EXTRA_ASSET_KEYS
LIABILITY_KEYS = ["credit_card", "mortgage", "student_loan"]
# Income/expense/miscellaneous accounts don't carry forward month to month
# (balances.recompute_account_balances resets them to 0 each month) - they
# represent that single month's flow, not a running balance.
FLOW_KEYS = [
    "salary",
    "mortgage_payment",
    "student_loan_payment",
    "groceries",
    "food_and_drink",
    "health",
    "travel",
    "shopping",
    "entertainment",
    "subscriptions",
    "side_project",
]
CAREER_LABELS = ["Software Engineer @ Initech", "Senior Engineer @ Initech", "Staff Engineer @ Globex"]


def month_end_date(dt):
    """Return YYYY-MM-DD string for the last day of dt's month."""
    last = monthrange(dt.year, dt.month)[1]
    return f"{dt.year:04d}-{dt.month:02d}-{last:02d}"


EXTRA_ACCOUNT_SPECS = [
    ("property", "Property", "asset"),
    ("credit_card", "Credit Card", "liability"),
    ("mortgage", "Mortgage", "liability"),
    ("student_loan", "Student Loan", "liability"),
    ("salary", "Salary (monthly)", "income"),
    ("mortgage_payment", "Mortgage Payment (monthly)", "expense"),
    ("student_loan_payment", "Student Loan Payment (monthly)", "expense"),
    ("groceries", "Groceries", "expense"),
    ("food_and_drink", "Food and Drink", "expense"),
    ("health", "Health", "expense"),
    ("travel", "Travel", "expense"),
    ("shopping", "Shopping", "expense"),
    ("entertainment", "Entertainment", "expense"),
    ("subscriptions", "Subscriptions", "expense"),
    ("side_project", "Side Project", "miscellaneous"),
]


def build_accounts():
    """Build the seed asset accounts plus the extra asset/liability/income/expense accounts."""
    accounts = []
    order = 0
    for key in SEED_ASSET_KEYS:
        accounts.append(
            {
                "key": key,
                "label": SEED_LABELS[key],
                "is_active": 1,
                "sort_order": order,
                "color": SEED_COLORS[key],
                "account_type": "asset",
            }
        )
        order += 1
    for i, (key, label, account_type) in enumerate(EXTRA_ACCOUNT_SPECS):
        accounts.append(
            {
                "key": key,
                "label": label,
                "is_active": 1,
                "sort_order": order,
                "color": EXTRA_COLORS[i % len(EXTRA_COLORS)],
                "account_type": account_type,
            }
        )
        order += 1
    return accounts


def random_walk(rng, start, monthly_drift, noise, months, floor=0.0):
    """Generate a monthly random-walk series starting at `start`, drifting and noisy each step."""
    values = []
    val = start
    for _ in range(months):
        val = max(floor, val * (1 + monthly_drift + rng.uniform(-noise, noise)))
        values.append(round(val, 2))
    return values


def build_monthly_snapshots(rng, months):
    """Generate a monthly_snapshots row per month, with a random-walk balance per account.

    Per-account drift is deliberately much lower than each asset class's
    "textbook" real-world rate (e.g. property well under typical ~3-4%/yr
    appreciation). Net worth here is a small residual of much larger assets
    and debts, so leverage amplifies every drift rate into the net-worth
    CAGR the Projected tab reads as the historical/default return -- these
    values are calibrated (empirically, across seeds/month-counts) so that
    blended net-worth CAGR lands around a realistic ~9%/yr rather than the
    25-35%+ a naive "market rate" per account would produce.

    Args:
        rng: A seeded `random.Random` instance for reproducible output.
        months: Number of months of history to generate, ending this month.

    Returns:
        A list of monthly_snapshots row dicts, oldest month first.
    """
    now = datetime.now().replace(day=1)
    dates = [now - relativedelta(months=i) for i in range(months)]
    dates.reverse()

    series = {
        "checking": random_walk(rng, 4000, 0.00083, 0.06, months, floor=200),
        "saving": random_walk(rng, 8000, 0.002466, 0.03, months, floor=0),
        "k401": random_walk(rng, 15000, 0.005654, 0.04, months, floor=0),
        "roth": random_walk(rng, 6000, 0.005654, 0.05, months, floor=0),
        "hsa": random_walk(rng, 1500, 0.004074, 0.03, months, floor=0),
        "property": random_walk(rng, 350000, 0.000995, 0.005, months, floor=0),
        "credit_card": random_walk(rng, 800, 0.0, 0.15, months, floor=0),
        "mortgage": random_walk(rng, 280000, -0.000501, 0.002, months, floor=0),
        "student_loan": random_walk(rng, 22000, -0.001852, 0.005, months, floor=0),
        "salary": random_walk(rng, 6500, 0.003, 0.0, months, floor=0),
        "mortgage_payment": random_walk(rng, 2000, 0.0, 0.01, months, floor=0),
        "student_loan_payment": random_walk(rng, 320, 0.0, 0.01, months, floor=0),
        "groceries": random_walk(rng, 600, 0.002, 0.10, months, floor=0),
        "food_and_drink": random_walk(rng, 350, 0.005, 0.15, months, floor=0),
        "health": random_walk(rng, 120, 0.005, 0.20, months, floor=0),
        "travel": random_walk(rng, 150, 0.0, 0.60, months, floor=0),
        "shopping": random_walk(rng, 250, 0.005, 0.25, months, floor=0),
        "entertainment": random_walk(rng, 100, 0.005, 0.25, months, floor=0),
        "subscriptions": random_walk(rng, 90, 0.01, 0.05, months, floor=0),
    }

    snapshots = []
    career_idx_switch = months // 3
    for i, dt in enumerate(dates):
        row = {"date": month_end_date(dt)}
        for key, vals in series.items():
            row[key] = vals[i]
        if rng.random() < 0.15:
            row["side_project"] = None
        else:
            row["side_project"] = round(rng.uniform(0, 400), 2)
        row["career_label"] = CAREER_LABELS[min(i // max(career_idx_switch, 1), len(CAREER_LABELS) - 1)]
        assets_total = sum(row[k] for k in ASSET_KEYS)
        liabilities_total = sum(row[k] for k in LIABILITY_KEYS)
        row["net_worth"] = round(assets_total - liabilities_total, 2)
        snapshots.append(row)
    return snapshots


# Each template describes one recurring line-item that can show up on a
# statement. "account_key" is the accounts-table key its amount rolls up
# into once applied ("__skip__" mimics a line the user left unassigned, to
# exercise that filter too — most discretionary spending has no matching
# account since the seed accounts only track a few expense categories).
# "desc" may be a list of merchant names to pick from, for variety.
# "freq" is the probability a given statement includes this line at all;
# "count" is how many times it repeats when it does (e.g. multiple grocery
# runs in a month).
BANK_LINE_TEMPLATES = [
    dict(
        desc="PAYROLL DEPOSIT",
        amount=(3100, 3400),
        direction="credit",
        account_key="salary",
        category="income",
        freq=1.0,
        count=(1, 1),
    ),
    dict(
        desc="MORTGAGE PAYMENT",
        amount=(1950, 2050),
        direction="debit",
        account_key="mortgage_payment",
        category="housing",
        freq=1.0,
        count=(1, 1),
    ),
    dict(
        desc="STUDENT LOAN PAYMENT",
        amount=(280, 360),
        direction="debit",
        account_key="student_loan_payment",
        category="debt payment",
        freq=1.0,
        count=(1, 1),
    ),
    dict(
        desc=["WHOLE FOODS MARKET", "TRADER JOE'S", "SAFEWAY", "KROGER"],
        amount=(25, 140),
        direction="debit",
        account_key="groceries",
        category="groceries",
        freq=1.0,
        count=(2, 4),
    ),
    dict(
        desc="ONLINE TRANSFER TO SAVINGS",
        amount=(200, 900),
        direction="debit",
        account_key="__skip__",
        category="transfer",
        freq=0.6,
        count=(1, 1),
    ),
    dict(
        desc="CREDIT CARD PAYMENT",
        amount=(400, 1500),
        direction="debit",
        account_key="__skip__",
        category="credit card payment",
        freq=0.85,
        count=(1, 1),
    ),
    dict(
        desc="SIDE HUSTLE LLC DIRECT DEP",
        amount=(50, 400),
        direction="credit",
        account_key="side_project",
        category="income",
        freq=0.5,
        count=(1, 1),
    ),
    dict(
        desc="ATM WITHDRAWAL",
        amount=(40, 120),
        direction="debit",
        account_key="__skip__",
        category="cash",
        freq=0.25,
        count=(1, 1),
    ),
    dict(
        desc="INTEREST PAYMENT",
        amount=(1, 20),
        direction="credit",
        account_key="__skip__",
        category="interest",
        freq=0.5,
        count=(1, 1),
    ),
    dict(
        desc="VENMO PAYMENT",
        amount=(15, 150),
        direction="debit",
        account_key="__skip__",
        category="personal",
        freq=0.3,
        count=(1, 2),
    ),
]

CREDIT_CARD_LINE_TEMPLATES = [
    dict(
        desc="NETFLIX.COM",
        amount=(15.49, 15.49),
        direction="debit",
        account_key="subscriptions",
        category="subscriptions",
        freq=1.0,
        count=(1, 1),
    ),
    dict(
        desc="SPOTIFY USA",
        amount=(10.99, 10.99),
        direction="debit",
        account_key="subscriptions",
        category="subscriptions",
        freq=1.0,
        count=(1, 1),
    ),
    dict(
        desc="ICLOUD STORAGE",
        amount=(2.99, 9.99),
        direction="debit",
        account_key="subscriptions",
        category="subscriptions",
        freq=0.4,
        count=(1, 1),
    ),
    dict(
        desc=["CHIPOTLE", "STARBUCKS", "SWEETGREEN", "LOCAL DINER"],
        amount=(8, 30),
        direction="debit",
        account_key="food_and_drink",
        category="dining",
        freq=0.9,
        count=(2, 5),
    ),
    dict(
        desc="UBER EATS",
        amount=(20, 55),
        direction="debit",
        account_key="food_and_drink",
        category="dining",
        freq=0.4,
        count=(1, 2),
    ),
    dict(
        desc=["AMAZON.COM", "TARGET", "BEST BUY"],
        amount=(15, 220),
        direction="debit",
        account_key="shopping",
        category="shopping",
        freq=0.8,
        count=(1, 3),
    ),
    dict(
        desc="SHELL OIL",
        amount=(35, 70),
        direction="debit",
        account_key="__skip__",
        category="gas",
        freq=0.6,
        count=(1, 2),
    ),
    dict(
        desc="UBER TRIP",
        amount=(10, 40),
        direction="debit",
        account_key="__skip__",
        category="transport",
        freq=0.3,
        count=(1, 2),
    ),
    dict(
        desc="PLANET FITNESS",
        amount=(25, 25),
        direction="debit",
        account_key="health",
        category="fitness",
        freq=0.7,
        count=(1, 1),
    ),
    dict(
        desc="CVS PHARMACY",
        amount=(10, 60),
        direction="debit",
        account_key="health",
        category="health",
        freq=0.5,
        count=(1, 1),
    ),
    dict(
        desc="ELECTRIC COMPANY",
        amount=(70, 160),
        direction="debit",
        account_key="__skip__",
        category="utilities",
        freq=1.0,
        count=(1, 1),
    ),
    dict(
        desc="COMCAST XFINITY",
        amount=(75, 110),
        direction="debit",
        account_key="__skip__",
        category="utilities",
        freq=0.9,
        count=(1, 1),
    ),
    dict(
        desc="VERIZON WIRELESS",
        amount=(85, 120),
        direction="debit",
        account_key="__skip__",
        category="utilities",
        freq=0.9,
        count=(1, 1),
    ),
    dict(
        desc="DELTA AIR LINES",
        amount=(200, 650),
        direction="debit",
        account_key="travel",
        category="travel",
        freq=0.1,
        count=(1, 1),
    ),
    dict(
        desc="MARRIOTT HOTELS",
        amount=(150, 500),
        direction="debit",
        account_key="travel",
        category="travel",
        freq=0.08,
        count=(1, 1),
    ),
    dict(
        desc="AMC THEATRES",
        amount=(12, 45),
        direction="debit",
        account_key="entertainment",
        category="entertainment",
        freq=0.3,
        count=(1, 1),
    ),
    dict(
        desc="TICKETMASTER",
        amount=(40, 200),
        direction="debit",
        account_key="entertainment",
        category="entertainment",
        freq=0.15,
        count=(1, 1),
    ),
    dict(
        desc="STEAM GAMES",
        amount=(5, 60),
        direction="debit",
        account_key="entertainment",
        category="entertainment",
        freq=0.2,
        count=(1, 1),
    ),
    dict(
        desc="REFUND - AMAZON.COM",
        amount=(10, 60),
        direction="credit",
        account_key="__skip__",
        category="refund",
        freq=0.15,
        count=(1, 1),
    ),
]


def random_date_in_month(rng, dt, latest_allowed=None):
    """Pick a random day within dt's month, capped at `latest_allowed` if it falls in that month."""
    last_day = monthrange(dt.year, dt.month)[1]
    if latest_allowed and dt.year == latest_allowed.year and dt.month == latest_allowed.month:
        last_day = min(last_day, latest_allowed.day)
    day = rng.randint(1, max(last_day, 1))
    return f"{dt.year:04d}-{dt.month:02d}-{day:02d}"


def build_statement_lines(rng, templates, dt, labels, source, latest_allowed):
    """Randomly instantiate line-item templates into concrete statement transaction lines.

    Each template fires with its own probability (`freq`) and, when it does,
    repeats a random number of times (`count`) within a random amount range.

    Args:
        rng: A seeded `random.Random` instance for reproducible output.
        templates: List of line-item template dicts (see `BANK_LINE_TEMPLATES`
            / `CREDIT_CARD_LINE_TEMPLATES`).
        dt: The statement's month (used to date each generated line).
        labels: Mapping of account key to display label.
        source: Parser source tag to stamp on each line (e.g. "llm", "text", "csv").
        latest_allowed: Latest datetime a generated line's date may fall on.

    Returns:
        A list of transaction line dicts, sorted by date.
    """
    lines = []
    for tmpl in templates:
        if rng.random() > tmpl["freq"]:
            continue
        lo, hi = tmpl["amount"]
        for _ in range(rng.randint(*tmpl["count"])):
            desc = rng.choice(tmpl["desc"]) if isinstance(tmpl["desc"], list) else tmpl["desc"]
            amount = round(rng.uniform(lo, hi), 2)
            direction = tmpl["direction"]
            account_key = tmpl["account_key"]
            lines.append(
                {
                    "desc": desc,
                    "amount": amount,
                    "raw": ("+" if direction == "credit" else "-") + f"${amount:,.2f}",
                    "account_key": account_key,
                    "account_label": labels.get(account_key),
                    "date": random_date_in_month(rng, dt, latest_allowed),
                    "direction": direction,
                    "source": source,
                    "category_guess": tmpl["category"],
                    "confidence": rng.choices(["high", "medium", "low"], weights=[6, 3, 1])[0]
                    if source == "llm"
                    else None,
                }
            )
    lines.sort(key=lambda line: line["date"])
    return lines


def build_import_snapshots(rng, months, accounts, statement_months):
    """Generate import_snapshots rows simulating bank and credit-card statement imports.

    Args:
        rng: A seeded `random.Random` instance for reproducible output.
        months: Total number of months of history being generated.
        accounts: List of account dicts (used to label transaction lines).
        statement_months: Number of most-recent months to generate statements for.

    Returns:
        A list of import_snapshots row dicts, oldest month first.
    """
    labels = {a["key"]: a["label"] for a in accounts}
    now = datetime.now().replace(day=1)
    today = datetime.now()
    dates = [now - relativedelta(months=i) for i in range(min(months, statement_months))]
    dates.reverse()

    snapshots = []
    for dt in dates:
        month_date = month_end_date(dt)
        month_key = month_date[:7]

        bank_source = rng.choices(["llm", "text"], weights=[7, 3])[0]
        bank_lines = build_statement_lines(rng, BANK_LINE_TEMPLATES, dt, labels, bank_source, today)
        snapshots.append(
            {
                "month_date": month_date,
                "imported_at": datetime.now().isoformat(),
                "filename": f"statement-{month_key}.pdf",
                "lines": bank_lines,
            }
        )

        if rng.random() < 0.75:
            use_csv = rng.random() < 0.4
            cc_source = "csv" if use_csv else rng.choices(["llm", "text"], weights=[7, 3])[0]
            cc_lines = build_statement_lines(rng, CREDIT_CARD_LINE_TEMPLATES, dt, labels, cc_source, today)
            snapshots.append(
                {
                    "month_date": month_date,
                    "imported_at": datetime.now().isoformat(),
                    "filename": f"credit-card-{month_key}.{'csv' if use_csv else 'pdf'}",
                    "lines": cc_lines,
                }
            )
    return snapshots


def build_account_transactions(snapshots, import_snapshots):
    """Derive account_transactions rows that are consistent, by construction, with `snapshots`.

    Asset/liability accounts get one "absolute" (set-balance) transaction per
    month, equal to that month's snapshot value - mirroring how a diligent
    user would read a statement balance each month (none of the generated
    import lines are assigned to asset/liability accounts directly; see
    `BANK_LINE_TEMPLATES`/`CREDIT_CARD_LINE_TEMPLATES`).

    Income/expense/miscellaneous accounts don't carry forward month to month
    (see `balances.recompute_account_balances`), so each month's
    transactions must sum to that month's snapshot value on their own: any
    amount already covered by a generated, assigned import line is kept as
    an "import"-sourced transaction (linked back to its `import_snapshots`
    entry by position index), and the remainder is filled in with one
    manual "delta" transaction.

    Args:
        snapshots: The monthly_snapshots rows from `build_monthly_snapshots`.
        import_snapshots: The import_snapshots rows from `build_import_snapshots`.

    Returns:
        A list of account_transactions row dicts, each with an
        `import_snapshot_index` key (int or None), matching the shape
        `db_backup.dump_database` produces.
    """
    now = datetime.now().isoformat()
    imported_by_key_month = {}
    for idx, imp in enumerate(import_snapshots):
        for line in imp["lines"]:
            key = line.get("account_key")
            if not key or key == "__skip__":
                continue
            imported_by_key_month.setdefault((key, imp["month_date"]), []).append((idx, line))

    transactions = []
    for snap in snapshots:
        month_date = snap["date"]

        for key in ASSET_KEYS + LIABILITY_KEYS:
            value = snap.get(key)
            if value is None:
                continue
            transactions.append(
                {
                    "account_key": key,
                    "month_date": month_date,
                    "txn_date": month_date,
                    "description": "Statement balance",
                    "amount": value,
                    "type": "absolute",
                    "source": "manual",
                    "import_snapshot_index": None,
                    "created_at": now,
                }
            )

        for key in FLOW_KEYS:
            target = snap.get(key)
            imported_lines = imported_by_key_month.get((key, month_date), [])
            imported_total = 0.0
            for idx, line in imported_lines:
                transactions.append(
                    {
                        "account_key": key,
                        "month_date": month_date,
                        "txn_date": line.get("date") or month_date,
                        "description": line.get("desc"),
                        "amount": line["amount"],
                        "type": "delta",
                        "source": "import",
                        "import_snapshot_index": idx,
                        "created_at": now,
                    }
                )
                imported_total += line["amount"]

            if target is None:
                continue
            remainder = round(target - imported_total, 2)
            if imported_lines and abs(remainder) < 0.01:
                continue
            transactions.append(
                {
                    "account_key": key,
                    "month_date": month_date,
                    "txn_date": month_date,
                    "description": "Manual adjustment" if imported_lines else "Manual entry",
                    "amount": remainder,
                    "type": "delta",
                    "source": "manual",
                    "import_snapshot_index": None,
                    "created_at": now,
                }
            )

    return transactions


def materialize_snapshots_via_recompute(accounts, target_snapshots, transactions):
    """Run the real recompute engine over `transactions` and return the resulting monthly_snapshots rows.

    `build_account_transactions` derives transactions from a rough target
    balance per (account, month), but the *authoritative* balance for each
    month is always whatever replaying its transactions produces
    (asset/liability accounts carry forward month to month; income/expense/
    miscellaneous accounts reset to 0 each month - see
    `balances.recompute_account_balances`). Rather than re-deriving that
    logic here (and risking it drifting out of sync), this loads the
    transactions into a scratch in-memory database, runs the real recompute
    engine over it, and reads the results back out - so the generated mock
    data is provably consistent with the production system, not just
    "probably right by construction."

    Args:
        accounts: Account dicts, as returned by `build_accounts`.
        target_snapshots: The monthly_snapshots rows to seed dates/career_labels from.
        transactions: The account_transactions rows to replay.

    Returns:
        A new list of monthly_snapshots row dicts with recomputed balances
        and net_worth, one per `target_snapshots` row (oldest first).
    """
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(ACCOUNTS_SCHEMA_SQL)
    conn.execute(MONTHLY_SNAPSHOTS_BASE_SCHEMA_SQL)
    conn.execute(IMPORT_SNAPSHOTS_SCHEMA_SQL)
    conn.execute(ACCOUNT_TRANSACTIONS_SCHEMA_SQL)

    for acct in accounts:
        conn.execute(
            "INSERT INTO accounts (key, label, is_active, sort_order, color, account_type) VALUES (?, ?, ?, ?, ?, ?)",
            (acct["key"], acct["label"], acct["is_active"], acct["sort_order"], acct["color"], acct["account_type"]),
        )
        conn.execute(f'ALTER TABLE monthly_snapshots ADD COLUMN "{acct["key"]}" REAL')

    for snap in target_snapshots:
        conn.execute(
            "INSERT INTO monthly_snapshots (date, career_label) VALUES (?, ?)",
            (snap["date"], snap.get("career_label")),
        )

    for txn in transactions:
        conn.execute(
            "INSERT INTO account_transactions "
            "(account_key, month_date, txn_date, description, amount, type, source, import_snapshot_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)",
            (
                txn["account_key"],
                txn["month_date"],
                txn["txn_date"],
                txn["description"],
                txn["amount"],
                txn["type"],
                txn["source"],
                txn["created_at"],
            ),
        )
    conn.commit()

    for acct in accounts:
        recompute_account_balances(conn, acct["key"])
    conn.commit()

    result = [dict(row) for row in conn.execute("SELECT * FROM monthly_snapshots ORDER BY date").fetchall()]
    conn.close()
    for row in result:
        row.pop("id", None)
    return result


def generate(months, seed, statement_months=18):
    """Generate a full mock backup envelope (accounts, snapshots, imports, and transactions).

    Args:
        months: Number of months of net-worth history to generate.
        seed: RNG seed, for reproducible output.
        statement_months: Number of most-recent months to generate imported
            statements/transactions for.

    Returns:
        A JSON-serializable dict in the same shape as `db_backup.dump_database`.

    Raises:
        AssertionError: If the generated payload fails `validate_payload`.
    """
    rng = random.Random(seed)
    accounts = build_accounts()
    target_snapshots = build_monthly_snapshots(rng, months)
    imports = build_import_snapshots(rng, months, accounts, statement_months)
    transactions = build_account_transactions(target_snapshots, imports)
    snapshots = materialize_snapshots_via_recompute(accounts, target_snapshots, transactions)

    payload = {
        "schema_version": SCHEMA_VERSION,
        "exported_at": datetime.now().isoformat(),
        "accounts": accounts,
        "monthly_snapshots": snapshots,
        "import_snapshots": imports,
        "account_transactions": transactions,
    }
    err = validate_payload(payload)
    if err:
        raise AssertionError(f"generated mock data failed self-validation: {err}")
    return payload


def main():
    """Parse CLI args, generate mock data, write it to disk, and optionally load it into SQLite."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--out", default="mock_data/sample_finances.json", help="Path to write the JSON envelope")
    parser.add_argument("--months", type=int, default=30, help="Number of months of history to generate")
    parser.add_argument("--seed", type=int, default=42, help="RNG seed, for reproducible output")
    parser.add_argument(
        "--statement-months",
        type=int,
        default=18,
        help="Number of recent months to generate imported statements/transactions for",
    )
    parser.add_argument("--load-into", help="Also (or instead) materialize a ready-to-use SQLite file at this path")
    args = parser.parse_args()

    payload = generate(args.months, args.seed, args.statement_months)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2))
    print(f"Wrote {out_path}")

    if args.load_into:
        target = Path(args.load_into)
        target.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(target, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            restore_database(conn, payload)
        finally:
            conn.close()
        print(f"Loaded mock data into {target}")


if __name__ == "__main__":
    main()
