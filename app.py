import csv
import io
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, redirect, render_template, request, url_for

app = Flask(__name__)
DB_PATH = Path(__file__).parent / "data" / "finances.db"

ACCOUNTS = ["checking", "saving", "k401", "roth", "hsa", "robinhood", "crypto", "car"]
ACCOUNT_LABELS = {
    "checking": "Checking",
    "saving": "Savings",
    "k401": "401(k)",
    "roth": "Roth IRA",
    "hsa": "HSA",
    "robinhood": "Robinhood",
    "crypto": "Crypto",
    "car": "Car",
}


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def all_snapshots():
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM monthly_snapshots ORDER BY date"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def latest_snapshot():
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM monthly_snapshots ORDER BY date DESC LIMIT 1"
    ).fetchone()
    conn.close()
    return dict(row) if row else {}


@app.route("/")
def index():
    rows = all_snapshots()
    latest = rows[-1] if rows else {}
    prev = rows[-2] if len(rows) >= 2 else {}

    # Net worth over time for chart
    dates = [r["date"][:7] for r in rows]  # YYYY-MM
    net_worths = [r["net_worth"] for r in rows]

    # Month-over-month change
    change = None
    if latest.get("net_worth") and prev.get("net_worth"):
        change = latest["net_worth"] - prev["net_worth"]

    # Account breakdown for current month (exclude nulls and zeros)
    breakdown = {
        ACCOUNT_LABELS[k]: latest.get(k)
        for k in ACCOUNTS
        if latest.get(k) and latest.get(k) > 0
    }

    chart_data = json.dumps({"dates": dates, "net_worths": net_worths})

    return render_template(
        "index.html",
        latest=latest,
        change=change,
        breakdown=json.dumps(breakdown),
        chart_data=chart_data,
        all_data=json.dumps(rows),
        account_labels=ACCOUNT_LABELS,
        accounts=ACCOUNTS,
    )


@app.route("/entry", methods=["GET", "POST"])
def entry():
    if request.method == "POST":
        form = request.form
        raw_date = form.get("date", "").strip()
        try:
            dt = datetime.strptime(raw_date, "%Y-%m")
            date_str = dt.strftime("%Y-%m-01")
        except ValueError:
            return render_template("entry.html", error="Invalid date format. Use YYYY-MM.", account_labels=ACCOUNT_LABELS, accounts=ACCOUNTS)

        def parse_field(name):
            val = form.get(name, "").strip().replace("$", "").replace(",", "")
            return float(val) if val else None

        conn = get_db()
        conn.execute(
            """INSERT OR REPLACE INTO monthly_snapshots
               (date, salary, rent, checking, saving, k401, roth, hsa,
                robinhood, crypto, car, net_worth, career_label)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                date_str,
                parse_field("salary"),
                parse_field("rent"),
                parse_field("checking"),
                parse_field("saving"),
                parse_field("k401"),
                parse_field("roth"),
                parse_field("hsa"),
                parse_field("robinhood"),
                parse_field("crypto"),
                parse_field("car"),
                parse_field("net_worth"),
                form.get("career_label", "").strip() or None,
            ),
        )
        conn.commit()
        conn.close()
        return redirect(url_for("index"))

    # Check if editing an existing month
    month_param = request.args.get("month", "").strip()
    editing = None
    if month_param:
        conn = get_db()
        row = conn.execute(
            "SELECT * FROM monthly_snapshots WHERE date = ?",
            (month_param + "-01",)
        ).fetchone()
        conn.close()
        if row:
            editing = dict(row)

    # Pre-fill date: use ?month param, or next month after latest
    if month_param:
        prefill_date = month_param
    else:
        latest = latest_snapshot()
        prefill_date = ""
        if latest.get("date"):
            from dateutil.relativedelta import relativedelta  # type: ignore
            try:
                next_month = datetime.strptime(latest["date"], "%Y-%m-%d") + relativedelta(months=1)
                prefill_date = next_month.strftime("%Y-%m")
            except Exception:
                pass

    return render_template(
        "entry.html",
        editing=editing,
        prefill_date=prefill_date,
        account_labels=ACCOUNT_LABELS,
        accounts=ACCOUNTS,
        error=None,
    )


@app.route("/export")
def export():
    rows = all_snapshots()
    output = io.StringIO()
    if rows:
        writer = csv.DictWriter(output, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=finances.csv"},
    )


if __name__ == "__main__":
    import socket
    hostname = socket.gethostname()
    try:
        local_ip = socket.gethostbyname(hostname)
    except Exception:
        local_ip = "127.0.0.1"
    print(f"\n  Local:   http://localhost:5001")
    print(f"  Network: http://{local_ip}:5001  (iPhone on same WiFi)\n")
    app.run(host="0.0.0.0", port=5001, debug=False)
