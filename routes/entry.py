"""Monthly entry page (date/life-update label only — balances come from transactions)."""

import re
from datetime import datetime

from dateutil.relativedelta import relativedelta  # type: ignore
from flask import Blueprint, redirect, render_template, request, url_for

from db import get_active_accounts, get_db, latest_snapshot, month_end_date

entry_bp = Blueprint("entry", __name__)


@entry_bp.route("/entry", methods=["GET", "POST"])
def entry():
    """Show the monthly balance-entry form (GET) or upsert a month's date/label (POST).

    Account balances are no longer submitted through this form - they're
    derived from `account_transactions` (added via the transaction routes
    and the statement-import flow) and cached into `monthly_snapshots` by
    `balances.recompute_account_balances`. POST here only validates the
    submitted month and upserts its `date`/`career_label`.

    Returns:
        On GET: the rendered entry form, prefilled for editing an existing
            month or for the next unrecorded month.
        On POST: a redirect to the entry form (if "apply" was clicked) or
            to the dashboard, or the re-rendered form with an error if the
            submitted date is invalid or out of range.
    """
    active_accounts = get_active_accounts()
    active_assets = [a for a in active_accounts if a["account_type"] == "asset"]
    active_liabilities = [a for a in active_accounts if a["account_type"] == "liability"]
    active_income = [a for a in active_accounts if a["account_type"] == "income"]
    active_expenses = [a for a in active_accounts if a["account_type"] == "expense"]
    active_miscellaneous = [a for a in active_accounts if a["account_type"] == "miscellaneous"]

    month_options = {}
    _end_dt = datetime.now().replace(day=1) + relativedelta(months=2)
    _cur = _end_dt
    while _cur >= datetime(2000, 1, 1):
        year = _cur.strftime("%Y")
        if year not in month_options:
            month_options[year] = []
        month_options[year].append(
            {
                "value": _cur.strftime("%Y-%m"),
                "label": _cur.strftime("%B %Y"),
            }
        )
        _cur -= relativedelta(months=1)

    with get_db() as _em_conn:
        _em_rows = _em_conn.execute("SELECT date FROM monthly_snapshots").fetchall()
    existing_months = {row["date"][:7] for row in _em_rows}

    if request.method == "POST":
        form = request.form
        raw_date = form.get("date", "").strip()
        max_date_dt = datetime.now().replace(day=1) + relativedelta(months=2)
        try:
            dt = datetime.strptime(raw_date, "%Y-%m")
            date_str = month_end_date(dt)
        except ValueError:
            return render_template(
                "entry.html",
                error="Invalid date format. Use YYYY-MM.",
                active_accounts=active_accounts,
                active_assets=active_assets,
                active_liabilities=active_liabilities,
                active_income=active_income,
                active_expenses=active_expenses,
                active_miscellaneous=active_miscellaneous,
                editing=None,
                prefill_date=raw_date,
                month_options=month_options,
                existing_months=existing_months,
            )

        if dt < datetime(2000, 1, 1) or dt > max_date_dt:
            return render_template(
                "entry.html",
                error=f"Date must be between 2000-01 and {max_date_dt.strftime('%Y-%m')}.",
                active_accounts=active_accounts,
                active_assets=active_assets,
                active_liabilities=active_liabilities,
                active_income=active_income,
                active_expenses=active_expenses,
                active_miscellaneous=active_miscellaneous,
                editing=None,
                prefill_date=raw_date,
                month_options=month_options,
                existing_months=existing_months,
            )

        career_label = re.sub(r"[\x00-\x1f\x7f]", "", form.get("career_label", "").strip())[:200] or None

        conn = get_db()
        existing = conn.execute("SELECT id FROM monthly_snapshots WHERE date = ?", (date_str,)).fetchone()
        if existing:
            conn.execute("UPDATE monthly_snapshots SET career_label = ? WHERE date = ?", (career_label, date_str))
        else:
            conn.execute("INSERT INTO monthly_snapshots (date, career_label) VALUES (?, ?)", (date_str, career_label))
        conn.commit()
        conn.close()
        if form.get("action") == "apply":
            return redirect(url_for("entry.entry") + "?month=" + raw_date)
        return redirect(url_for("dashboard.index"))

    month_param = request.args.get("month", "").strip()
    editing = None
    if month_param:
        conn = get_db()
        _dt = datetime.strptime(month_param, "%Y-%m")
        row = conn.execute(
            "SELECT * FROM monthly_snapshots WHERE date = ?",
            (month_end_date(_dt),),
        ).fetchone()
        conn.close()
        if row:
            editing = dict(row)

    if month_param:
        prefill_date = month_param
    else:
        latest = latest_snapshot()
        prefill_date = ""
        if latest.get("date"):
            try:
                next_month = datetime.strptime(latest["date"], "%Y-%m-%d") + relativedelta(months=1)
                prefill_date = next_month.strftime("%Y-%m")
            except Exception:
                pass

    return render_template(
        "entry.html",
        editing=editing,
        prefill_date=prefill_date,
        month_options=month_options,
        existing_months=existing_months,
        active_accounts=active_accounts,
        active_assets=active_assets,
        active_liabilities=active_liabilities,
        active_income=active_income,
        active_expenses=active_expenses,
        active_miscellaneous=active_miscellaneous,
        error=None,
    )
