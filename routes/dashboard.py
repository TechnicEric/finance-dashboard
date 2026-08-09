"""Dashboard and net-worth projection pages."""

import json

from flask import Blueprint, render_template

from db import all_snapshots, get_active_accounts, get_all_accounts, has_data

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
def index():
    """Render the net-worth dashboard with the latest snapshot, charts, and breakdowns."""
    rows = all_snapshots()
    rows_with_data = [r for r in rows if has_data(r)]
    latest = rows_with_data[-1] if rows_with_data else (rows[-1] if rows else {})
    prev = rows_with_data[-2] if len(rows_with_data) >= 2 else {}

    active_accounts = get_active_accounts()
    all_accounts = get_all_accounts()
    all_assets = [a for a in all_accounts if a["account_type"] == "asset"]
    all_liabilities = [a for a in all_accounts if a["account_type"] == "liability"]
    all_income = [a for a in all_accounts if a["account_type"] == "income"]
    all_expenses = [a for a in all_accounts if a["account_type"] == "expense"]

    dates = [r["date"][:7] for r in rows]
    net_worths = [r["net_worth"] for r in rows]

    change = None
    pct_change = None
    if latest.get("net_worth") and prev.get("net_worth"):
        change = latest["net_worth"] - prev["net_worth"]
        pct_change = (change / abs(prev["net_worth"])) * 100

    breakdown = {
        a["label"]: latest.get(a["key"])
        for a in active_accounts
        if a.get("account_type") == "asset" and latest.get(a["key"]) and latest.get(a["key"]) > 0
    }

    active_income = [a for a in active_accounts if a["account_type"] == "income"]
    active_expenses = [a for a in active_accounts if a["account_type"] == "expense"]
    total_income = sum(latest.get(a["key"]) or 0 for a in active_income)
    total_expenses = sum(latest.get(a["key"]) or 0 for a in active_expenses)
    net_cash_flow = total_income - total_expenses if (total_income or total_expenses) else None

    chart_data = json.dumps({"dates": dates, "net_worths": net_worths})

    return render_template(
        "index.html",
        latest=latest,
        change=change,
        pct_change=pct_change,
        breakdown=json.dumps(breakdown),
        chart_data=chart_data,
        all_data=json.dumps(rows),
        all_accounts=all_accounts,
        all_assets=all_assets,
        all_liabilities=all_liabilities,
        all_income=all_income,
        all_expenses=all_expenses,
        total_income=total_income,
        total_expenses=total_expenses,
        net_cash_flow=net_cash_flow,
    )


@dashboard_bp.route("/projected")
def projected():
    """Render the net-worth projection page, supplying historical chart data only."""
    rows = all_snapshots()
    dates = [r["date"][:7] for r in rows]
    net_worths = [r["net_worth"] for r in rows]
    last_date = rows[-1]["date"] if rows else None

    chart_data = json.dumps({"dates": dates, "net_worths": net_worths, "last_date": last_date})
    return render_template("projected.html", chart_data=chart_data, has_history=bool(rows))
