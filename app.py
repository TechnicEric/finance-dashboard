import csv
import io
import json
import os
import re
import shutil
import sqlite3
from calendar import monthrange
from datetime import datetime
from pathlib import Path

from dateutil.relativedelta import relativedelta  # type: ignore
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, redirect, render_template, request, url_for

from csv_parser import extract_statement_lines_csv
from db_backup import (
    ACCOUNT_TYPES,
    ACCOUNTS_SCHEMA_SQL,
    EXTRA_COLORS as _EXTRA_COLORS,
    IMPORT_SNAPSHOTS_SCHEMA_SQL,
    MONTHLY_SNAPSHOTS_BASE_SCHEMA_SQL,
    SEED_ACCOUNTS as _SEED_ACCOUNTS,
    SEED_COLORS as _SEED_COLORS,
    SEED_LABELS as _SEED_LABELS,
    dump_database,
    restore_database,
    validate_payload,
)
from llm_parser import LLMExtractionError, extract_statement_lines_llm, is_llm_configured
from pdf_parser import extract_statement_lines

load_dotenv()

app = Flask(__name__)
DB_PATH = Path(os.environ.get("FINANCE_DB_PATH") or (Path(__file__).parent / "data" / "finances.db"))


def month_end_date(dt):
    """Return YYYY-MM-DD string for the last day of dt's month."""
    last = monthrange(dt.year, dt.month)[1]
    return f"{dt.year:04d}-{dt.month:02d}-{last:02d}"


def get_db():
    """Open a new SQLite connection to the app database with row_factory set to sqlite3.Row."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Create tables if missing, seed default accounts, and run in-place schema migrations.

    Runs once at import time: creates the `accounts`, `monthly_snapshots`, and
    `import_snapshots` tables; seeds default accounts on first run; adds the
    `account_type` column for DBs created before it existed; and rounds any
    pre-existing balances to the nearest cent.
    """
    conn = get_db()
    conn.execute(ACCOUNTS_SCHEMA_SQL)
    conn.execute(MONTHLY_SNAPSHOTS_BASE_SCHEMA_SQL)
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
    conn.execute(IMPORT_SNAPSHOTS_SCHEMA_SQL)
    conn.commit()

    # Round any pre-existing balances to the nearest cent (fixes float drift from formula entry/imports)
    numeric_cols = [c[1] for c in conn.execute("PRAGMA table_info(monthly_snapshots)").fetchall() if c[2] == "REAL"]
    for col in numeric_cols:
        conn.execute(f'UPDATE monthly_snapshots SET "{col}" = ROUND("{col}", 2) WHERE "{col}" IS NOT NULL')
    conn.commit()
    conn.close()


def get_active_accounts():
    """Return active accounts as dicts, ordered by sort_order."""
    conn = get_db()
    rows = conn.execute(
        "SELECT key, label, color, account_type FROM accounts WHERE is_active=1 ORDER BY sort_order"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_all_accounts():
    """Return all accounts (active and inactive) as dicts, ordered by sort_order."""
    conn = get_db()
    rows = conn.execute(
        "SELECT key, label, color, is_active, account_type FROM accounts ORDER BY sort_order"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_months_data(all_accts):
    """Count how many recorded months have a non-zero balance for each account.

    Args:
        all_accts: List of account dicts (as returned by `get_all_accounts`).

    Returns:
        A dict mapping each account's key to its non-zero/non-null month count.
    """
    conn = get_db()
    months_data = {}
    for acct in all_accts:
        key = acct["key"]
        count = conn.execute(
            f'SELECT COUNT(*) FROM monthly_snapshots WHERE "{key}" IS NOT NULL AND "{key}" != 0'
        ).fetchone()[0]
        months_data[key] = count
    conn.close()
    return months_data


def all_snapshots():
    """Return all monthly_snapshots rows as dicts, ordered by date."""
    conn = get_db()
    rows = conn.execute("SELECT * FROM monthly_snapshots ORDER BY date").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def latest_snapshot():
    """Return the most recent monthly_snapshots row as a dict, or {} if none exist."""
    conn = get_db()
    row = conn.execute("SELECT * FROM monthly_snapshots ORDER BY date DESC LIMIT 1").fetchone()
    conn.close()
    return dict(row) if row else {}


@app.route("/")
def index():
    """Render the net-worth dashboard with the latest snapshot, charts, and breakdowns."""
    rows = all_snapshots()
    latest = rows[-1] if rows else {}
    prev = rows[-2] if len(rows) >= 2 else {}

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


@app.route("/projected")
def projected():
    """Render the net-worth projection page, supplying historical chart data only."""
    rows = all_snapshots()
    dates = [r["date"][:7] for r in rows]
    net_worths = [r["net_worth"] for r in rows]
    last_date = rows[-1]["date"] if rows else None

    chart_data = json.dumps({"dates": dates, "net_worths": net_worths, "last_date": last_date})
    return render_template("projected.html", chart_data=chart_data, has_history=bool(rows))


@app.route("/entry", methods=["GET", "POST"])
def entry():
    """Show the monthly balance-entry form (GET) or save a submitted month (POST).

    On POST, validates the submitted month, evaluates each account field
    (supporting simple "+"/"-" formulas), computes or reads net worth,
    upserts the `monthly_snapshots` row, and applies any pending import
    deletions before redirecting.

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

        def evaluate_formula(s):
            """Sum a simple "+"/"-" chained-amount formula like "100+50-20", or return None."""
            s = s.strip().replace("$", "").replace(",", "").replace(" ", "")
            if not re.match(r"^[+\-]?\d+(\.\d+)?([+\-]\d+(\.\d+)?)*$", s):
                return None
            tokens = re.findall(r"[+\-]?\d+(?:\.\d+)?", s)
            return sum(float(t) for t in tokens) if tokens else None

        def parse_field(name):
            """Parse a submitted form field as a formula or plain currency amount, or return None."""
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
        existing = conn.execute("SELECT * FROM monthly_snapshots WHERE date = ?", (date_str,)).fetchone()
        existing_data = dict(existing) if existing else {}

        all_accts = get_all_accounts()
        active_keys = {a["key"] for a in active_accounts}

        data = {
            "date": date_str,
            "career_label": re.sub(r"[\x00-\x1f\x7f]", "", form.get("career_label", "").strip())[:200] or None,
        }

        for acct in all_accts:
            key = acct["key"]
            if key in active_keys:
                val = parse_field(key)
                data[key] = round(max(0, val), 2) if val is not None else None
            else:
                data[key] = existing_data.get(key)

        net_worth_raw = parse_field("net_worth")
        if net_worth_raw:
            data["net_worth"] = round(net_worth_raw, 2)
        else:
            asset_total = sum(v for a in all_accts if a["account_type"] == "asset" for v in [data.get(a["key"])] if v)
            liab_total = sum(
                v for a in all_accts if a["account_type"] == "liability" for v in [data.get(a["key"])] if v
            )
            net = asset_total - liab_total
            data["net_worth"] = round(net, 2) if (asset_total or liab_total) else None

        cols = list(data.keys())
        placeholders = ["?" for _ in cols]
        conn.execute(
            f"INSERT OR REPLACE INTO monthly_snapshots ({','.join(cols)}) VALUES ({','.join(placeholders)})",
            list(data.values()),
        )

        try:
            pending_deleted_ids = [int(i) for i in json.loads(form.get("pending_deleted_snapshot_ids", "[]"))]
        except (json.JSONDecodeError, TypeError, ValueError):
            pending_deleted_ids = []
        if pending_deleted_ids:
            placeholders_del = ",".join("?" for _ in pending_deleted_ids)
            conn.execute(
                f"DELETE FROM import_snapshots WHERE month_date = ? AND id IN ({placeholders_del})",
                [date_str] + pending_deleted_ids,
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
        active_income=active_income,
        active_expenses=active_expenses,
        active_miscellaneous=active_miscellaneous,
        error=None,
    )


@app.route("/api/months/<month>", methods=["GET"])
def get_month(month):
    """Look up the monthly_snapshots row for one month.

    Args:
        month: Month string in "YYYY-MM" format, from the URL path.

    Returns:
        JSON with `exists: False` if the month is invalid or has no
        snapshot, otherwise `exists: True` and the snapshot row as `data`.
    """
    try:
        dt = datetime.strptime(month, "%Y-%m")
    except ValueError:
        return jsonify({"exists": False})
    date_str = month_end_date(dt)
    with get_db() as conn:
        row = conn.execute("SELECT * FROM monthly_snapshots WHERE date = ?", (date_str,)).fetchone()
    if row is None:
        return jsonify({"exists": False})
    return jsonify({"exists": True, "data": dict(row)})


@app.route("/api/months/<month>", methods=["DELETE"])
def delete_month(month):
    """Delete the monthly_snapshots row for one month.

    Args:
        month: Month string in "YYYY-MM" format, from the URL path.

    Returns:
        JSON `{"ok": True}` on success, or a 400 JSON error response if
        `month` isn't a valid "YYYY-MM" string.
    """
    try:
        dt = datetime.strptime(month, "%Y-%m")
    except ValueError:
        return jsonify({"ok": False, "error": "Invalid month"}), 400
    date_str = month_end_date(dt)
    conn = get_db()
    conn.execute("DELETE FROM monthly_snapshots WHERE date = ?", (date_str,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/statement-previews", methods=["POST"])
def parse_statement():
    """Preview-parse an uploaded bank/credit-card statement into transaction lines.

    Never writes to the database — this endpoint is preview-only. CSVs are
    parsed heuristically; PDFs try the LLM parser first (if configured) and
    fall back to the regex heuristic parser on failure.

    Returns:
        JSON with a `lines` list of parsed transactions, an `error` message
        if parsing failed or no file/transactions were found, and (for PDFs)
        a `warning` if the LLM path failed and the heuristic fallback was used.
    """
    f = request.files.get("statement")
    filename = (f.filename or "").lower() if f else ""
    if not f or not (filename.endswith(".pdf") or filename.endswith(".csv")):
        return jsonify({"lines": [], "error": "Please upload a PDF or CSV file."})
    data = f.stream.read(10_485_761)
    if len(data) > 10_485_760:
        return jsonify({"lines": [], "error": "File too large (max 10 MB)."})

    if filename.endswith(".csv"):
        try:
            lines = extract_statement_lines_csv(data)
        except ValueError as e:
            return jsonify({"lines": [], "error": str(e)})
        except Exception as e:
            return jsonify({"lines": [], "error": f"Unexpected error: {e}"})
        if not lines:
            return jsonify({"lines": [], "error": "No transactions found in this file."})
        return jsonify({"lines": lines, "error": None, "warning": None})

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


@app.route("/api/import-snapshots", methods=["POST"])
def create_import_snapshot():
    """Save a previewed statement import as a permanent import_snapshots row.

    Does not itself update `monthly_snapshots` balances; balance changes
    happen when the user re-saves the month via `entry()`.

    Returns:
        JSON `{"ok": True}` on success, or a 400 JSON error response if the
        request body, month, or lines are invalid.
    """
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
    """Return saved import snapshots for one month as JSON, newest first."""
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
    return jsonify(
        [
            {"id": r["id"], "imported_at": r["imported_at"], "filename": r["filename"], "lines": json.loads(r["lines"])}
            for r in rows
        ]
    )


@app.route("/api/import-snapshots/<int:snapshot_id>", methods=["DELETE"])
def delete_import_snapshot(snapshot_id):
    """Delete a saved import snapshot and reverse its effect on that month's balances.

    Sums each affected account's imported transaction amounts and subtracts
    that delta back out of the month's stored balances (and net worth),
    rounding to 2 decimal places, before deleting the import_snapshots row.

    Args:
        snapshot_id: Primary key of the import_snapshots row to delete.

    Returns:
        JSON `{"ok": True, "updated_balances": {...}}` on success (with the
        recalculated balances, if any), or a 404 JSON error if not found.
    """
    updated_balances = {}
    with get_db() as conn:
        row = conn.execute("SELECT month_date, lines FROM import_snapshots WHERE id = ?", (snapshot_id,)).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Not found"}), 404

        try:
            lines = json.loads(row["lines"])
        except (json.JSONDecodeError, TypeError):
            lines = []

        deltas = {}
        for line in lines:
            if not isinstance(line, dict):
                continue
            key = line.get("account_key")
            if not key or key == "__skip__":
                continue
            deltas[key] = deltas.get(key, 0) + (line.get("amount") or 0)

        if deltas:
            snap_row = conn.execute("SELECT * FROM monthly_snapshots WHERE date = ?", (row["month_date"],)).fetchone()
            if snap_row is not None:
                snap_data = dict(snap_row)
                accts_by_key = {a["key"]: a for a in get_all_accounts()}
                net_worth_delta = 0.0

                for key, amount in deltas.items():
                    acct = accts_by_key.get(key)
                    if acct is None or key not in snap_data:
                        continue
                    current = snap_data.get(key) or 0
                    updated_balances[key] = round(max(0, current - amount), 2)
                    if acct["account_type"] == "asset":
                        net_worth_delta -= amount
                    elif acct["account_type"] == "liability":
                        net_worth_delta += amount

                if updated_balances:
                    set_clauses = [f'"{k}" = ?' for k in updated_balances]
                    values = list(updated_balances.values())
                    if snap_data.get("net_worth") is not None and net_worth_delta:
                        set_clauses.append("net_worth = ?")
                        values.append(round(snap_data["net_worth"] + net_worth_delta, 2))
                    values.append(row["month_date"])
                    conn.execute(
                        f"UPDATE monthly_snapshots SET {', '.join(set_clauses)} WHERE date = ?",
                        values,
                    )

        conn.execute("DELETE FROM import_snapshots WHERE id = ?", (snapshot_id,))
    return jsonify({"ok": True, "updated_balances": updated_balances})


@app.route("/accounts")
def accounts():
    """Render the account management page, listing all accounts and their recorded months."""
    all_accts = get_all_accounts()
    months_data = get_months_data(all_accts)
    return render_template("accounts.html", accounts=all_accts, months_data=months_data, error=None)


def generate_account_key(label, existing_keys):
    """Derive a unique, SQL-safe column key from a display label.

    Args:
        label: The account's human-readable display name.
        existing_keys: Set of account keys already in use.

    Returns:
        A lowercase key of letters/digits/underscores starting with a letter,
        suffixed with a numeric counter (e.g. "checking_2") if needed to
        avoid colliding with `existing_keys`.
    """
    base = re.sub(r"\s+", "_", label.strip().lower())
    base = re.sub(r"[^a-z0-9_]", "", base)
    base = re.sub(r"^[^a-z]+", "", base)
    if not base:
        base = "account"
    key = base
    n = 2
    while key in existing_keys:
        key = f"{base}_{n}"
        n += 1
    return key


@app.route("/accounts", methods=["POST"])
def create_account():
    """Create a new account: generate its key, add a monthly_snapshots column, and insert the row.

    Returns:
        A redirect to the accounts page on success, or the re-rendered
        accounts page with an error if the display name is missing.
    """
    label = request.form.get("label", "").strip()

    def render_error(msg):
        """Re-render the accounts page with an error message."""
        accts = get_all_accounts()
        return render_template("accounts.html", accounts=accts, months_data=get_months_data(accts), error=msg)

    if not label:
        return render_error("Display name is required.")

    conn = get_db()
    existing_keys = {r[0] for r in conn.execute("SELECT key FROM accounts").fetchall()}
    key = generate_account_key(label, existing_keys)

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
    if account_type not in ACCOUNT_TYPES:
        account_type = "asset"

    conn.execute(
        "INSERT INTO accounts (key, label, is_active, sort_order, color, account_type) VALUES (?, ?, 1, ?, ?, ?)",
        (key, label, next_order, color, account_type),
    )
    conn.commit()
    conn.close()
    return redirect(url_for("accounts"))


@app.route("/api/accounts/<key>", methods=["PATCH"])
def update_account(key):
    """Update an existing account's label, type, and/or active status.

    Only the fields present in the request body are updated.

    Args:
        key: Account key from the URL path identifying the account to update.

    Returns:
        JSON `{"ok": True}` on success, or a 400 JSON error response if the
        submitted label is empty or the account type is invalid.
    """
    data = request.get_json(silent=True) or {}
    conn = get_db()

    if "label" in data:
        label = (data.get("label") or "").strip()
        if not label:
            conn.close()
            return jsonify({"ok": False, "error": "Display name cannot be empty."}), 400
        conn.execute("UPDATE accounts SET label = ? WHERE key = ?", (label, key))

    if "account_type" in data:
        account_type = data.get("account_type")
        if account_type not in ACCOUNT_TYPES:
            conn.close()
            return jsonify({"ok": False, "error": "Invalid account type."}), 400
        conn.execute("UPDATE accounts SET account_type = ? WHERE key = ?", (account_type, key))

    if "is_active" in data:
        conn.execute("UPDATE accounts SET is_active = ? WHERE key = ?", (1 if data.get("is_active") else 0, key))

    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/accounts/<key>", methods=["DELETE"])
def delete_account(key):
    """Delete an account and drop its column from monthly_snapshots.

    Args:
        key: Account key from the URL path identifying the account to delete.

    Returns:
        JSON `{"ok": True}` on success, or a 400/404 JSON error response if
        the key is invalid or the account doesn't exist.
    """
    if not re.match(r"^[a-z][a-z0-9_]*$", key):
        return jsonify({"ok": False, "error": "Invalid key"}), 400
    conn = get_db()
    acct = conn.execute("SELECT id FROM accounts WHERE key = ?", (key,)).fetchone()
    if not acct:
        conn.close()
        return jsonify({"ok": False, "error": "Not found"}), 404
    conn.execute("DELETE FROM accounts WHERE key = ?", (key,))
    existing_cols = [c[1] for c in conn.execute("PRAGMA table_info(monthly_snapshots)").fetchall()]
    if key in existing_cols:
        conn.execute(f'ALTER TABLE monthly_snapshots DROP COLUMN "{key}"')
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/transactions")
def transactions():
    """Render the transactions page, flattening all saved import snapshots into one list.

    Returns:
        The rendered transactions.html template with each transaction line
        annotated with its month, source filename, and whether it was
        skipped (unassigned to an account) during import.
    """
    conn = get_db()
    rows = conn.execute("SELECT id, month_date, filename, lines FROM import_snapshots ORDER BY month_date").fetchall()
    conn.close()

    txns = []
    for snap in rows:
        try:
            lines = json.loads(snap["lines"])
        except (json.JSONDecodeError, TypeError):
            lines = []
        for i, line in enumerate(lines):
            if not isinstance(line, dict):
                continue
            account_key = line.get("account_key")
            txns.append(
                {
                    "id": f"{snap['id']}-{i}",
                    "month": snap["month_date"][:7],
                    "date": line.get("date") or snap["month_date"],
                    "desc": line.get("desc") or "",
                    "amount": line.get("amount"),
                    "direction": line.get("direction"),
                    "account_key": account_key,
                    "account_label": line.get("account_label"),
                    "category_guess": line.get("category_guess"),
                    "source": line.get("source"),
                    "filename": snap["filename"],
                    "skipped": not account_key or account_key == "__skip__",
                }
            )

    return render_template("transactions.html", transactions=txns, all_accounts=get_all_accounts())


@app.route("/export")
def export():
    """Export all monthly_snapshots rows as a downloadable CSV file.

    Returns:
        A CSV file response with `Content-Disposition: attachment`, or an
        empty CSV body if there are no snapshots.
    """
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


def make_pre_import_backup():
    """Copy the current DB file to data/backups/ before a restore overwrites it.

    Returns:
        The backup file's Path, or None if there's no existing/non-empty
        database file to protect.
    """
    if not DB_PATH.exists() or DB_PATH.stat().st_size == 0:
        return None
    backup_dir = DB_PATH.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = backup_dir / f"{DB_PATH.stem}-pre-import-{ts}{DB_PATH.suffix}"
    shutil.copy2(DB_PATH, dest)
    return dest


@app.route("/backups")
def get_backup():
    """Export the full database as a downloadable timestamped JSON backup file."""
    conn = get_db()
    payload = dump_database(conn)
    conn.close()
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Response(
        json.dumps(payload, indent=2),
        mimetype="application/json",
        headers={"Content-Disposition": f"attachment; filename=finance-backup-{ts}.json"},
    )


@app.route("/backups/restore", methods=["POST"])
def restore_backup():
    """Restore the database from an uploaded JSON backup file.

    Validates the upload, backs up the current database first via
    `make_pre_import_backup`, then replaces all data via `restore_database`,
    rolling back on failure.

    Returns:
        The rendered accounts page with a success message on success, or
        with an error message if the upload is missing/invalid/too large,
        isn't valid JSON, fails validation, or the restore itself fails.
    """

    def render_result(error=None, success=None):
        """Re-render the accounts page with an error or success message."""
        accts = get_all_accounts()
        return render_template(
            "accounts.html", accounts=accts, months_data=get_months_data(accts), error=error, success=success
        )

    f = request.files.get("backup_file")
    if not f or not f.filename.lower().endswith(".json"):
        return render_result(error="Please upload a .json backup file.")
    raw = f.stream.read(52_428_801)
    if len(raw) > 52_428_800:
        return render_result(error="File too large (max 50 MB).")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return render_result(error="That file isn't valid JSON.")

    err = validate_payload(payload)
    if err:
        return render_result(error=f"Invalid backup file: {err}")

    backup_path = make_pre_import_backup()
    conn = sqlite3.connect(DB_PATH, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        restore_database(conn, payload)
    except Exception as e:
        conn.close()
        return render_result(error=f"Restore failed and was rolled back: {e}")
    conn.close()

    msg = "Backup restored successfully."
    if backup_path:
        msg += f" Your previous data was saved to data/backups/{backup_path.name}."
    return render_result(success=msg)


init_db()

if __name__ == "__main__":
    import socket

    hostname = socket.gethostname()
    try:
        local_ip = socket.gethostbyname(hostname)
    except Exception:
        local_ip = "127.0.0.1"
    print("\n  Local:   http://localhost:5001")
    print(f"  Network: http://{local_ip}:5001  (iPhone on same WiFi)\n")
    app.run(host="0.0.0.0", port=5001, debug=False)
