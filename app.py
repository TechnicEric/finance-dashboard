import csv
import io
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from pdf_parser import extract_statement_lines
from llm_parser import extract_statement_lines_llm, LLMExtractionError, is_llm_configured

from dateutil.relativedelta import relativedelta  # type: ignore

from calendar import monthrange

from flask import Flask, Response, jsonify, redirect, render_template, request, url_for

app = Flask(__name__)
DB_PATH = Path(__file__).parent / "data" / "finances.db"

# Used only for seeding the accounts table on first run
_SEED_ACCOUNTS = ["checking", "saving", "k401", "roth", "hsa", "robinhood", "crypto", "car"]
_SEED_LABELS = {
    "checking": "Checking",
    "saving": "Savings",
    "k401": "401(k)",
    "roth": "Roth IRA",
    "hsa": "HSA",
    "robinhood": "Robinhood",
    "crypto": "Crypto",
    "car": "Car",
}
_SEED_COLORS = {
    "checking": "#6366f1",
    "saving": "#22d3ee",
    "k401": "#22c55e",
    "roth": "#f59e0b",
    "hsa": "#ec4899",
    "robinhood": "#8b5cf6",
    "crypto": "#14b8a6",
    "car": "#f97316",
}
_EXTRA_COLORS = ["#a855f7", "#ef4444", "#84cc16", "#06b6d4", "#fb923c", "#34d399"]


def month_end_date(dt):
    """Return YYYY-MM-DD string for the last day of dt's month."""
    last = monthrange(dt.year, dt.month)[1]
    return f"{dt.year:04d}-{dt.month:02d}-{last:02d}"


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE NOT NULL,
            label TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0,
            color TEXT NOT NULL DEFAULT '#94a3b8',
            account_type TEXT NOT NULL DEFAULT 'asset'
        )
    """)
    count = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    if count == 0:
        for i, key in enumerate(_SEED_ACCOUNTS):
            conn.execute(
                "INSERT INTO accounts (key, label, is_active, sort_order, color) VALUES (?, ?, 1, ?, ?)",
                (key, _SEED_LABELS[key], i, _SEED_COLORS[key]),
            )
    conn.commit()
    # Migrate existing DBs that predate the account_type column
    cols = [c[1] for c in conn.execute("PRAGMA table_info(accounts)").fetchall()]
    if "account_type" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN account_type TEXT NOT NULL DEFAULT 'asset'")
        conn.commit()
    # Migrate salary → cash_flow account and rent → expense account
    for key, label, atype, color in [
        ("salary", "Salary (annual)", "cash_flow", "#22c55e"),
        ("rent",   "Rent (monthly)",  "expense",   "#ef4444"),
    ]:
        if not conn.execute("SELECT id FROM accounts WHERE key=?", (key,)).fetchone():
            max_order = conn.execute("SELECT MAX(sort_order) FROM accounts").fetchone()[0] or 0
            conn.execute(
                "INSERT INTO accounts (key, label, is_active, sort_order, color, account_type) VALUES (?,?,1,?,?,?)",
                (key, label, max_order + 1, color, atype),
            )
    conn.commit()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS import_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            month_date TEXT NOT NULL,
            imported_at TEXT NOT NULL,
            filename TEXT,
            lines TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()


def get_active_accounts():
    conn = get_db()
    rows = conn.execute(
        "SELECT key, label, color, account_type FROM accounts WHERE is_active=1 ORDER BY sort_order"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_all_accounts():
    conn = get_db()
    rows = conn.execute(
        "SELECT key, label, color, is_active, account_type FROM accounts ORDER BY sort_order"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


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

    active_accounts = get_active_accounts()
    all_accounts = get_all_accounts()
    all_assets      = [a for a in all_accounts if a["account_type"] == "asset"]
    all_liabilities = [a for a in all_accounts if a["account_type"] == "liability"]
    all_cash_flows  = [a for a in all_accounts if a["account_type"] == "cash_flow"]
    all_expenses    = [a for a in all_accounts if a["account_type"] == "expense"]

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

    active_cash_flows = [a for a in active_accounts if a["account_type"] == "cash_flow"]
    active_expenses   = [a for a in active_accounts if a["account_type"] == "expense"]
    total_income     = sum(latest.get(a["key"]) or 0 for a in active_cash_flows)
    total_expenses   = sum(latest.get(a["key"]) or 0 for a in active_expenses)
    net_cash_flow    = total_income - total_expenses if (total_income or total_expenses) else None

    chart_data = json.dumps({"dates": dates, "net_worths": net_worths})

    return render_template(
        "index.html",
        latest=latest,
        change=change,
        pct_change=pct_change,
        breakdown=json.dumps(breakdown),
        chart_data=chart_data,
        all_data=json.dumps(rows),
        active_accounts=active_accounts,
        all_accounts=all_accounts,
        all_assets=all_assets,
        all_liabilities=all_liabilities,
        all_cash_flows=all_cash_flows,
        all_expenses=all_expenses,
        total_income=total_income,
        total_expenses=total_expenses,
        net_cash_flow=net_cash_flow,
    )


@app.route("/entry", methods=["GET", "POST"])
def entry():
    active_accounts = get_active_accounts()
    active_assets      = [a for a in active_accounts if a["account_type"] == "asset"]
    active_liabilities = [a for a in active_accounts if a["account_type"] == "liability"]
    active_cash_flows    = [a for a in active_accounts if a["account_type"] == "cash_flow"]
    active_expenses      = [a for a in active_accounts if a["account_type"] == "expense"]
    active_miscellaneous = [a for a in active_accounts if a["account_type"] == "miscellaneous"]

    month_options = {}
    _end_dt = datetime.now().replace(day=1) + relativedelta(months=2)
    _cur = _end_dt
    while _cur >= datetime(2000, 1, 1):
        year = _cur.strftime("%Y")
        if year not in month_options:
            month_options[year] = []
        month_options[year].append({
            "value": _cur.strftime("%Y-%m"),
            "label": _cur.strftime("%B %Y"),
        })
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
                active_cash_flows=active_cash_flows,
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
                active_cash_flows=active_cash_flows,
                active_expenses=active_expenses,
                active_miscellaneous=active_miscellaneous,
                editing=None,
                prefill_date=raw_date,
                month_options=month_options,
                existing_months=existing_months,
            )

        def evaluate_formula(s):
            s = s.strip().replace("$", "").replace(",", "").replace(" ", "")
            if not re.match(r'^[+\-]?\d+(\.\d+)?([+\-]\d+(\.\d+)?)*$', s):
                return None
            tokens = re.findall(r'[+\-]?\d+(?:\.\d+)?', s)
            return sum(float(t) for t in tokens) if tokens else None

        def parse_field(name):
            val = form.get(name, "").strip()
            if not val:
                return None
            result = evaluate_formula(val)
            if result is not None:
                return result
            val = val.replace("$", "").replace(",", "")
            return float(val) if val else None

        conn = get_db()

        # Read existing record to preserve inactive account data
        existing = conn.execute(
            "SELECT * FROM monthly_snapshots WHERE date = ?", (date_str,)
        ).fetchone()
        existing_data = dict(existing) if existing else {}

        all_accts = get_all_accounts()
        active_keys = {a["key"] for a in active_accounts}

        data = {
            "date": date_str,
            "career_label": re.sub(r'[\x00-\x1f\x7f]', '', form.get("career_label", "").strip())[:200] or None,
        }

        for acct in all_accts:
            key = acct["key"]
            if key in active_keys:
                val = parse_field(key)
                data[key] = max(0, val) if val is not None else None
            else:
                data[key] = existing_data.get(key)

        net_worth_raw = parse_field("net_worth")
        if net_worth_raw:
            data["net_worth"] = net_worth_raw
        else:
            asset_total = sum(v for a in all_accts if a["account_type"] == "asset"
                              for v in [data.get(a["key"])] if v)
            liab_total  = sum(v for a in all_accts if a["account_type"] == "liability"
                              for v in [data.get(a["key"])] if v)
            net = asset_total - liab_total
            data["net_worth"] = net if (asset_total or liab_total) else None

        cols = list(data.keys())
        placeholders = ["?" for _ in cols]
        conn.execute(
            f"INSERT OR REPLACE INTO monthly_snapshots ({','.join(cols)}) VALUES ({','.join(placeholders)})",
            list(data.values()),
        )
        conn.commit()
        conn.close()
        if form.get("action") == "apply":
            return redirect(url_for("entry") + "?month=" + raw_date)
        return redirect(url_for("index"))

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
        active_cash_flows=active_cash_flows,
        active_expenses=active_expenses,
        active_miscellaneous=active_miscellaneous,
        error=None,
    )


@app.route("/api/month-data")
def api_month_data():
    month = request.args.get("date", "").strip()
    try:
        dt = datetime.strptime(month, "%Y-%m")
    except ValueError:
        return jsonify({"exists": False})
    date_str = month_end_date(dt)
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM monthly_snapshots WHERE date = ?", (date_str,)
        ).fetchone()
    if row is None:
        return jsonify({"exists": False})
    return jsonify({"exists": True, "data": dict(row)})


@app.route("/parse-statement", methods=["POST"])
def parse_statement():
    f = request.files.get("statement")
    if not f or not f.filename.lower().endswith(".pdf"):
        return jsonify({"lines": [], "error": "Please upload a PDF file."})
    data = f.stream.read(10_485_761)
    if len(data) > 10_485_760:
        return jsonify({"lines": [], "error": "File too large (max 10 MB)."})

    warning = None
    lines = None
    if is_llm_configured():
        try:
            lines = extract_statement_lines_llm(data)
        except LLMExtractionError as e:
            warning = f"Smart extraction unavailable ({e}); showing basic text-scan results instead."
        except Exception:
            warning = "Smart extraction failed unexpectedly; showing basic text-scan results instead."

    if lines is None:
        try:
            lines = extract_statement_lines(data)
        except ValueError as e:
            return jsonify({"lines": [], "error": str(e)})
        except Exception as e:
            return jsonify({"lines": [], "error": f"Unexpected error: {e}"})

    if not lines:
        return jsonify({"lines": [], "error": "No dollar amounts found. This may be a scanned/image-based PDF."})
    return jsonify({"lines": lines, "error": None, "warning": warning})


@app.route("/save-import-snapshot", methods=["POST"])
def save_import_snapshot():
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"ok": False, "error": "Invalid request"}), 400
    month = data.get("month", "").strip()
    try:
        dt = datetime.strptime(month, "%Y-%m")
    except ValueError:
        return jsonify({"ok": False, "error": "Invalid month"}), 400
    lines = data.get("lines", [])
    if not isinstance(lines, list):
        return jsonify({"ok": False, "error": "Invalid lines"}), 400
    filename = str(data.get("filename", "") or "")[:255]
    with get_db() as conn:
        conn.execute(
            "INSERT INTO import_snapshots (month_date, imported_at, filename, lines) VALUES (?, ?, ?, ?)",
            (month_end_date(dt), datetime.now().isoformat(), filename, json.dumps(lines)),
        )
    return jsonify({"ok": True})


@app.route("/api/import-snapshots")
def api_import_snapshots():
    month = request.args.get("date", "").strip()
    try:
        dt = datetime.strptime(month, "%Y-%m")
    except ValueError:
        return jsonify([])
    date_str = month_end_date(dt)
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, imported_at, filename, lines FROM import_snapshots WHERE month_date = ? ORDER BY imported_at DESC",
            (date_str,),
        ).fetchall()
    return jsonify([
        {"id": r["id"], "imported_at": r["imported_at"], "filename": r["filename"], "lines": json.loads(r["lines"])}
        for r in rows
    ])


@app.route("/api/import-snapshots/<int:snapshot_id>", methods=["DELETE"])
def delete_import_snapshot(snapshot_id):
    with get_db() as conn:
        conn.execute("DELETE FROM import_snapshots WHERE id = ?", (snapshot_id,))
    return jsonify({"ok": True})


@app.route("/accounts")
def accounts():
    conn = get_db()
    all_accts = get_all_accounts()
    months_data = {}
    for acct in all_accts:
        key = acct["key"]
        count = conn.execute(
            f'SELECT COUNT(*) FROM monthly_snapshots WHERE "{key}" IS NOT NULL AND "{key}" != 0'
        ).fetchone()[0]
        months_data[key] = count
    conn.close()
    return render_template("accounts.html", accounts=all_accts, months_data=months_data, error=None)


@app.route("/accounts/add", methods=["POST"])
def add_account():
    key = request.form.get("key", "").strip().lower()
    label = request.form.get("label", "").strip()

    def render_error(msg):
        return render_template("accounts.html", accounts=get_all_accounts(), error=msg)

    if not label:
        return render_error("Display name is required.")
    if not re.match(r'^[a-z][a-z0-9_]*$', key):
        return render_error("Key must start with a letter and contain only lowercase letters, numbers, and underscores.")

    conn = get_db()
    existing = conn.execute("SELECT id FROM accounts WHERE key = ?", (key,)).fetchone()
    if existing:
        conn.close()
        return render_error(f"An account with key '{key}' already exists.")

    # Add column to monthly_snapshots if not already there
    existing_cols = [c[1] for c in conn.execute("PRAGMA table_info(monthly_snapshots)").fetchall()]
    if key not in existing_cols:
        conn.execute(f"ALTER TABLE monthly_snapshots ADD COLUMN {key} REAL")

    max_order = conn.execute("SELECT MAX(sort_order) FROM accounts").fetchone()[0]
    next_order = (max_order or 0) + 1

    count = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    all_colors = list(_SEED_COLORS.values()) + _EXTRA_COLORS
    color = all_colors[count % len(all_colors)]

    account_type = request.form.get("account_type", "asset").strip()
    if account_type not in ("asset", "liability", "cash_flow", "expense", "miscellaneous"):
        account_type = "asset"

    conn.execute(
        "INSERT INTO accounts (key, label, is_active, sort_order, color, account_type) VALUES (?, ?, 1, ?, ?, ?)",
        (key, label, next_order, color, account_type),
    )
    conn.commit()
    conn.close()
    return redirect(url_for("accounts"))


@app.route("/accounts/<key>/toggle", methods=["POST"])
def toggle_account(key):
    conn = get_db()
    conn.execute("UPDATE accounts SET is_active = 1 - is_active WHERE key = ?", (key,))
    conn.commit()
    conn.close()
    return redirect(url_for("accounts"))


@app.route("/accounts/<key>/delete", methods=["POST"])
def delete_account(key):
    if not re.match(r'^[a-z][a-z0-9_]*$', key):
        return redirect(url_for("accounts"))
    conn = get_db()
    acct = conn.execute("SELECT id FROM accounts WHERE key = ?", (key,)).fetchone()
    if not acct:
        conn.close()
        return redirect(url_for("accounts"))
    conn.execute("DELETE FROM accounts WHERE key = ?", (key,))
    existing_cols = [c[1] for c in conn.execute("PRAGMA table_info(monthly_snapshots)").fetchall()]
    if key in existing_cols:
        conn.execute(f'ALTER TABLE monthly_snapshots DROP COLUMN "{key}"')
    conn.commit()
    conn.close()
    return redirect(url_for("accounts"))


@app.route("/accounts/<key>/rename", methods=["POST"])
def rename_account(key):
    label = request.form.get("label", "").strip()
    if not label:
        return render_template("accounts.html", accounts=get_all_accounts(), error="Display name cannot be empty.")
    conn = get_db()
    conn.execute("UPDATE accounts SET label = ? WHERE key = ?", (label, key))
    conn.commit()
    conn.close()
    return redirect(url_for("accounts"))


@app.route("/delete-month", methods=["POST"])
def delete_month():
    date_str = request.form.get("date", "").strip()
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        return redirect(url_for("index"))
    conn = get_db()
    conn.execute("DELETE FROM monthly_snapshots WHERE date = ?", (date_str,))
    conn.commit()
    conn.close()
    return redirect(url_for("index"))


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


init_db()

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
