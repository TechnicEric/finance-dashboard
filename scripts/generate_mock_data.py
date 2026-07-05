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

from db_backup import (  # noqa: E402
    SCHEMA_VERSION,
    SEED_LABELS,
    SEED_COLORS,
    EXTRA_COLORS,
    validate_payload,
    restore_database,
)

SEED_ASSET_KEYS = ["checking", "saving", "k401", "roth", "hsa"]
EXTRA_ASSET_KEYS = ["property"]
ASSET_KEYS = SEED_ASSET_KEYS + EXTRA_ASSET_KEYS
LIABILITY_KEYS = ["credit_card", "mortgage", "student_loan"]
CAREER_LABELS = ["Software Engineer @ Initech", "Senior Engineer @ Initech", "Staff Engineer @ Globex"]


def month_end_date(dt):
    last = monthrange(dt.year, dt.month)[1]
    return f"{dt.year:04d}-{dt.month:02d}-{last:02d}"


def build_accounts():
    accounts = []
    order = 0
    for key in SEED_ASSET_KEYS:
        accounts.append({
            "key": key, "label": SEED_LABELS[key], "is_active": 1,
            "sort_order": order, "color": SEED_COLORS[key], "account_type": "asset",
        })
        order += 1
    accounts.append({
        "key": "property", "label": "Property", "is_active": 1,
        "sort_order": order, "color": EXTRA_COLORS[4], "account_type": "asset",
    })
    order += 1
    accounts.append({
        "key": "credit_card", "label": "Credit Card", "is_active": 1,
        "sort_order": order, "color": EXTRA_COLORS[0], "account_type": "liability",
    })
    order += 1
    accounts.append({
        "key": "mortgage", "label": "Mortgage", "is_active": 1,
        "sort_order": order, "color": EXTRA_COLORS[5], "account_type": "liability",
    })
    order += 1
    accounts.append({
        "key": "student_loan", "label": "Student Loan", "is_active": 1,
        "sort_order": order, "color": EXTRA_COLORS[6], "account_type": "liability",
    })
    order += 1
    accounts.append({
        "key": "salary", "label": "Salary (monthly)", "is_active": 1,
        "sort_order": order, "color": EXTRA_COLORS[1], "account_type": "income",
    })
    order += 1
    accounts.append({
        "key": "mortgage_payment", "label": "Mortgage Payment (monthly)", "is_active": 1,
        "sort_order": order, "color": EXTRA_COLORS[2], "account_type": "expense",
    })
    order += 1
    accounts.append({
        "key": "groceries", "label": "Groceries", "is_active": 1,
        "sort_order": order, "color": EXTRA_COLORS[7], "account_type": "expense",
    })
    order += 1
    accounts.append({
        "key": "subscriptions", "label": "Subscriptions", "is_active": 1,
        "sort_order": order, "color": EXTRA_COLORS[8], "account_type": "expense",
    })
    order += 1
    accounts.append({
        "key": "side_project", "label": "Side Project", "is_active": 1,
        "sort_order": order, "color": EXTRA_COLORS[3], "account_type": "miscellaneous",
    })
    return accounts


def random_walk(rng, start, monthly_drift, noise, months, floor=0.0):
    values = []
    val = start
    for _ in range(months):
        val = max(floor, val * (1 + monthly_drift + rng.uniform(-noise, noise)))
        values.append(round(val, 2))
    return values


def build_monthly_snapshots(rng, months):
    now = datetime.now().replace(day=1)
    dates = [now - relativedelta(months=i) for i in range(months)]
    dates.reverse()

    series = {
        "checking": random_walk(rng, 4000, 0.01, 0.06, months, floor=200),
        "saving": random_walk(rng, 8000, 0.012, 0.03, months, floor=0),
        "k401": random_walk(rng, 15000, 0.018, 0.04, months, floor=0),
        "roth": random_walk(rng, 6000, 0.02, 0.05, months, floor=0),
        "hsa": random_walk(rng, 1500, 0.015, 0.03, months, floor=0),
        "property": random_walk(rng, 350000, 0.003, 0.005, months, floor=0),
        "credit_card": random_walk(rng, 800, 0.0, 0.15, months, floor=0),
        "mortgage": random_walk(rng, 280000, -0.003, 0.002, months, floor=0),
        "student_loan": random_walk(rng, 22000, -0.008, 0.005, months, floor=0),
        "salary": random_walk(rng, 6500, 0.003, 0.0, months, floor=0),
        "mortgage_payment": random_walk(rng, 2000, 0.0, 0.01, months, floor=0),
        "groceries": random_walk(rng, 600, 0.002, 0.10, months, floor=0),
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


# (description, amount range, direction, account_key, category_guess, source) — account_key
# "__skip__" mimics a line the user left unassigned, to exercise that filter too.
IMPORT_LINE_TEMPLATES = [
    ("PAYROLL DEPOSIT", (3100, 3400), "credit", "salary", "salary", "llm"),
    ("WHOLE FOODS MARKET", (60, 140), "debit", "groceries", "groceries", "llm"),
    ("TRADER JOE'S", (30, 90), "debit", "groceries", "groceries", "text"),
    ("NETFLIX.COM", (15.49, 15.49), "debit", "subscriptions", "subscriptions", "text"),
    ("SPOTIFY USA", (10.99, 10.99), "debit", "subscriptions", "subscriptions", "llm"),
    ("MORTGAGE PAYMENT", (1950, 2050), "debit", "mortgage_payment", "housing", "text"),
    ("ELECTRIC COMPANY", (70, 160), "debit", "__skip__", "utilities", "llm"),
    ("AMAZON.COM", (20, 200), "debit", "__skip__", "shopping", "llm"),
]


def build_import_snapshots(rng, months, accounts):
    labels = {a["key"]: a["label"] for a in accounts}
    now = datetime.now().replace(day=1)
    dates = [now - relativedelta(months=i) for i in range(min(months, 6))]
    dates.reverse()

    snapshots = []
    for dt in dates:
        month_date = month_end_date(dt)
        lines = []
        for desc, (lo, hi), direction, account_key, category, source in IMPORT_LINE_TEMPLATES:
            amount = round(rng.uniform(lo, hi), 2)
            lines.append({
                "desc": desc,
                "amount": amount,
                "raw": ("+" if direction == "credit" else "-") + f"${amount:,.2f}",
                "account_key": account_key,
                "account_label": labels.get(account_key),
                "date": month_date,
                "direction": direction,
                "source": source,
                "category_guess": category,
                "confidence": "high" if source == "text" else rng.choice(["high", "medium"]),
            })
        snapshots.append({
            "month_date": month_date,
            "imported_at": datetime.now().isoformat(),
            "filename": f"statement-{month_date[:7]}.pdf",
            "lines": lines,
        })
    return snapshots


def generate(months, seed):
    rng = random.Random(seed)
    accounts = build_accounts()
    payload = {
        "schema_version": SCHEMA_VERSION,
        "exported_at": datetime.now().isoformat(),
        "accounts": accounts,
        "monthly_snapshots": build_monthly_snapshots(rng, months),
        "import_snapshots": build_import_snapshots(rng, months, accounts),
    }
    err = validate_payload(payload)
    if err:
        raise AssertionError(f"generated mock data failed self-validation: {err}")
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--out", default="mock_data/sample_finances.json", help="Path to write the JSON envelope")
    parser.add_argument("--months", type=int, default=30, help="Number of months of history to generate")
    parser.add_argument("--seed", type=int, default=42, help="RNG seed, for reproducible output")
    parser.add_argument("--load-into", help="Also (or instead) materialize a ready-to-use SQLite file at this path")
    args = parser.parse_args()

    payload = generate(args.months, args.seed)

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
