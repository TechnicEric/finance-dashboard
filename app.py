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

from balances import parse_amount, recompute_account_balances, recompute_net_worth
from csv_parser import extract_statement_lines_csv
from db_backup import (
    ACCOUNT_TRANSACTIONS_IMPORT_INDEX_SQL,
    ACCOUNT_TRANSACTIONS_INDEX_SQL,
    ACCOUNT_TRANSACTIONS_SCHEMA_SQL,
    ACCOUNT_TYPES,
    ACCOUNTS_SCHEMA_SQL,
    EXTRA_COLORS as _EXTRA_COLORS,
    IMPORT_SNAPSHOTS_SCHEMA_SQL,
    MONTHLY_SNAPSHOTS_BASE_SCHEMA_SQL,
    SEED_ACCOUNTS as _SEED_ACCOUNTS,
    SEED_COLORS as _SEED_COLORS,
    SEED_LABELS as _SEED_LABELS,
    TRANSACTION_TYPES,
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

    Runs once at import time: creates the `accounts`, `monthly_snapshots`,
    `import_snapshots`, and `account_transactions` tables; seeds default
    accounts on first run; adds the `account_type` column for DBs created
    before it existed; and rounds any pre-existing balances to the nearest
    cent. Does not migrate pre-existing raw balances into
    `account_transactions` - run `scripts/migrate_to_transactions.py` once
    for that.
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
    conn.execute(ACCOUNT_TRANSACTIONS_SCHEMA_SQL)
    conn.execute(ACCOUNT_TRANSACTIONS_INDEX_SQL)
    conn.execute(ACCOUNT_TRANSACTIONS_IMPORT_INDEX_SQL)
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


def _has_data(row):
    """Return True if a monthly_snapshots row has any recorded value beyond its date/label."""
    return any(v is not None for k, v in row.items() if k not in ("id", "date", "career_label"))


@app.route("/")
def index():
    """Render the net-worth dashboard with the latest snapshot, charts, and breakdowns."""
    rows = all_snapshots()
    rows_with_data = [r for r in rows if _has_data(r)]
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
    """Delete one month's snapshot, transactions, and imports, then cascade-recompute.

    The next chronological month's cached balances (if any) assumed this
    month as their starting point, so every account is recomputed forward
    from there after the deletion.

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
    next_row = conn.execute(
        "SELECT date FROM monthly_snapshots WHERE date > ? ORDER BY date LIMIT 1", (date_str,)
    ).fetchone()
    next_date = next_row[0] if next_row else None

    conn.execute("DELETE FROM account_transactions WHERE month_date = ?", (date_str,))
    conn.execute("DELETE FROM import_snapshots WHERE month_date = ?", (date_str,))
    conn.execute("DELETE FROM monthly_snapshots WHERE date = ?", (date_str,))

    if next_date is not None:
        for acct in get_all_accounts():
            recompute_account_balances(conn, acct["key"], next_date)

    conn.commit()
    conn.close()
    return jsonify({"ok": True})


_IMPORT_SOURCED_ERROR = (
    "Import-sourced transactions can only be changed by editing the import in the Imported Statements panel."
)


@app.route("/api/months/<month>/transactions", methods=["GET"])
def get_month_transactions(month):
    """Return every account_transactions row for one month.

    Used by entry.html to render each account's transaction list.

    Args:
        month: Month string in "YYYY-MM" format, from the URL path.

    Returns:
        JSON list of transaction rows, or an empty list if `month` is
        invalid.
    """
    try:
        dt = datetime.strptime(month, "%Y-%m")
    except ValueError:
        return jsonify([])
    date_str = month_end_date(dt)
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, account_key, txn_date, description, amount, type, source, import_snapshot_id "
            "FROM account_transactions WHERE month_date = ? ORDER BY account_key, txn_date, id",
            (date_str,),
        ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/months/<month>/transactions", methods=["POST"])
def create_month_transaction(month):
    """Add one manual transaction for an account in the given month.

    Auto-creates the month's monthly_snapshots row if it doesn't exist yet,
    then recomputes the account's cached balances forward from this month.

    Args:
        month: Month string in "YYYY-MM" format, from the URL path.

    Returns:
        JSON `{"ok": True, "transaction": {...}, "updated_balance": ...,
        "net_worth": ...}` on success, or a 400 JSON error response.
    """
    try:
        dt = datetime.strptime(month, "%Y-%m")
    except ValueError:
        return jsonify({"ok": False, "error": "Invalid month"}), 400
    date_str = month_end_date(dt)

    data = request.get_json(silent=True)
    if not data:
        return jsonify({"ok": False, "error": "Invalid request"}), 400

    account_key = str(data.get("account_key", "")).strip()
    accts_by_key = {a["key"]: a for a in get_all_accounts()}
    if account_key not in accts_by_key:
        return jsonify({"ok": False, "error": "Unknown account"}), 400

    txn_type = data.get("type", "delta")
    if txn_type not in TRANSACTION_TYPES:
        return jsonify({"ok": False, "error": "Invalid type"}), 400

    amount = parse_amount(str(data.get("amount", "")))
    if amount is None:
        return jsonify({"ok": False, "error": "Invalid amount"}), 400

    txn_date = str(data.get("txn_date", "")).strip() or date_str
    description = str(data.get("description") or "").strip()[:255] or None
    amount = round(amount, 2)

    conn = get_db()
    if not conn.execute("SELECT id FROM monthly_snapshots WHERE date = ?", (date_str,)).fetchone():
        conn.execute("INSERT INTO monthly_snapshots (date) VALUES (?)", (date_str,))

    cur = conn.execute(
        "INSERT INTO account_transactions "
        "(account_key, month_date, txn_date, description, amount, type, source, import_snapshot_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 'manual', NULL, ?)",
        (account_key, date_str, txn_date, description, amount, txn_type, datetime.now().isoformat()),
    )
    new_id = cur.lastrowid

    recompute_account_balances(conn, account_key, date_str)
    conn.commit()

    snap = conn.execute("SELECT * FROM monthly_snapshots WHERE date = ?", (date_str,)).fetchone()
    updated_balance = snap[account_key] if snap else None
    net_worth = snap["net_worth"] if snap else None
    conn.close()

    return jsonify(
        {
            "ok": True,
            "transaction": {
                "id": new_id,
                "account_key": account_key,
                "txn_date": txn_date,
                "description": description,
                "amount": amount,
                "type": txn_type,
                "source": "manual",
                "import_snapshot_id": None,
            },
            "updated_balance": updated_balance,
            "net_worth": net_worth,
        }
    )


@app.route("/api/transactions/<int:txn_id>", methods=["PATCH"])
def update_transaction(txn_id):
    """Edit a manual transaction's date/description/amount/type.

    Import-sourced transactions are rejected - they're only editable via the
    Imported Statements panel's Edit flow, which keeps import_snapshots.lines
    and account_transactions from being mutated by two independent paths.

    Args:
        txn_id: Primary key of the account_transactions row to edit.

    Returns:
        JSON `{"ok": True, "updated_balance": ..., "net_worth": ...}` on
        success, or a 400/404 JSON error response.
    """
    conn = get_db()
    row = conn.execute("SELECT * FROM account_transactions WHERE id = ?", (txn_id,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"ok": False, "error": "Not found"}), 404
    if row["source"] != "manual":
        conn.close()
        return jsonify({"ok": False, "error": _IMPORT_SOURCED_ERROR}), 400

    data = request.get_json(silent=True)
    if not data:
        conn.close()
        return jsonify({"ok": False, "error": "Invalid request"}), 400

    txn_type = data.get("type", row["type"])
    if txn_type not in TRANSACTION_TYPES:
        conn.close()
        return jsonify({"ok": False, "error": "Invalid type"}), 400

    amount = parse_amount(str(data.get("amount", row["amount"])))
    if amount is None:
        conn.close()
        return jsonify({"ok": False, "error": "Invalid amount"}), 400

    txn_date = str(data.get("txn_date", "")).strip() or row["txn_date"]
    description = str(data.get("description", row["description"] or "") or "").strip()[:255] or None

    conn.execute(
        "UPDATE account_transactions SET txn_date = ?, description = ?, amount = ?, type = ? WHERE id = ?",
        (txn_date, description, round(amount, 2), txn_type, txn_id),
    )
    recompute_account_balances(conn, row["account_key"], row["month_date"])
    conn.commit()

    snap = conn.execute("SELECT * FROM monthly_snapshots WHERE date = ?", (row["month_date"],)).fetchone()
    updated_balance = snap[row["account_key"]] if snap else None
    net_worth = snap["net_worth"] if snap else None
    conn.close()
    return jsonify({"ok": True, "updated_balance": updated_balance, "net_worth": net_worth})


@app.route("/api/transactions/<int:txn_id>", methods=["DELETE"])
def delete_transaction(txn_id):
    """Delete a manual transaction and recompute its account's balances forward.

    Import-sourced transactions are rejected - see `update_transaction`.

    Args:
        txn_id: Primary key of the account_transactions row to delete.

    Returns:
        JSON `{"ok": True, "updated_balance": ..., "net_worth": ...}` on
        success, or a 400/404 JSON error response.
    """
    conn = get_db()
    row = conn.execute("SELECT * FROM account_transactions WHERE id = ?", (txn_id,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"ok": False, "error": "Not found"}), 404
    if row["source"] != "manual":
        conn.close()
        return jsonify({"ok": False, "error": _IMPORT_SOURCED_ERROR}), 400

    conn.execute("DELETE FROM account_transactions WHERE id = ?", (txn_id,))
    recompute_account_balances(conn, row["account_key"], row["month_date"])
    conn.commit()

    snap = conn.execute("SELECT * FROM monthly_snapshots WHERE date = ?", (row["month_date"],)).fetchone()
    updated_balance = snap[row["account_key"]] if snap else None
    net_worth = snap["net_worth"] if snap else None
    conn.close()
    return jsonify({"ok": True, "updated_balance": updated_balance, "net_worth": net_worth})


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

    Also inserts one `account_transactions` row (type='delta',
    source='import') per assigned (non-"__skip__") line, auto-creating the
    month's monthly_snapshots row if needed, then recomputes every affected
    account's cached balances forward from this month.

    Returns:
        JSON `{"ok": True, "updated_balances": {...}, "net_worth": ...}` on
        success, or a 400 JSON error response if the request body, month, or
        lines are invalid.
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
    date_str = month_end_date(dt)

    conn = get_db()
    cur = conn.execute(
        "INSERT INTO import_snapshots (month_date, imported_at, filename, lines) VALUES (?, ?, ?, ?)",
        (date_str, datetime.now().isoformat(), filename, json.dumps(lines)),
    )
    import_id = cur.lastrowid

    if not conn.execute("SELECT id FROM monthly_snapshots WHERE date = ?", (date_str,)).fetchone():
        conn.execute("INSERT INTO monthly_snapshots (date) VALUES (?)", (date_str,))

    valid_keys = {a["key"] for a in get_all_accounts()}
    affected_keys = set()
    now = datetime.now().isoformat()
    for line in lines:
        if not isinstance(line, dict):
            continue
        key = line.get("account_key")
        amount = line.get("amount")
        if not key or key == "__skip__" or key not in valid_keys or amount is None:
            continue
        conn.execute(
            "INSERT INTO account_transactions "
            "(account_key, month_date, txn_date, description, amount, type, source, import_snapshot_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'delta', 'import', ?, ?)",
            (key, date_str, line.get("date") or date_str, line.get("desc"), amount, import_id, now),
        )
        affected_keys.add(key)

    for key in affected_keys:
        recompute_account_balances(conn, key, date_str)
    conn.commit()

    snap = conn.execute("SELECT * FROM monthly_snapshots WHERE date = ?", (date_str,)).fetchone()
    updated_balances = {key: snap[key] for key in affected_keys} if snap else {}
    net_worth = snap["net_worth"] if snap else None
    conn.close()
    return jsonify({"ok": True, "updated_balances": updated_balances, "net_worth": net_worth})


@app.route("/api/import-snapshots")
def api_import_snapshots():
    """Return saved import snapshots for one month as JSON, newest first.

    Each snapshot is annotated with `linked`: whether it has any matching
    `account_transactions` rows. Imports saved before the transaction-ledger
    migration have none (their dollars are already folded into that month's
    single migrated balance) - the client uses this to disable Edit for
    those, since Edit re-inserts transactions and would double-count them.
    """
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
        result = []
        for r in rows:
            linked = conn.execute(
                "SELECT 1 FROM account_transactions WHERE import_snapshot_id = ? LIMIT 1", (r["id"],)
            ).fetchone()
            result.append(
                {
                    "id": r["id"],
                    "imported_at": r["imported_at"],
                    "filename": r["filename"],
                    "lines": json.loads(r["lines"]),
                    "linked": linked is not None,
                }
            )
    return jsonify(result)


@app.route("/api/import-snapshots/<int:snapshot_id>", methods=["DELETE"])
def delete_import_snapshot(snapshot_id):
    """Delete a saved import snapshot and its linked account_transactions.

    Deletes only the transaction rows this import actually created (found
    via `import_snapshot_id`), then fully recomputes each affected account's
    cached balances - never a delta subtracted against a possibly-stale
    stored value. Imports that predate the transaction-ledger migration have
    no linked transactions, so deleting one is correctly balance-neutral.

    Args:
        snapshot_id: Primary key of the import_snapshots row to delete.

    Returns:
        JSON `{"ok": True, "updated_balances": {...}, "net_worth": ...}` on
        success, or a 404 JSON error if not found.
    """
    conn = get_db()
    row = conn.execute("SELECT month_date FROM import_snapshots WHERE id = ?", (snapshot_id,)).fetchone()
    if row is None:
        conn.close()
        return jsonify({"ok": False, "error": "Not found"}), 404
    month_date = row["month_date"]

    affected_keys = [
        r["account_key"]
        for r in conn.execute(
            "SELECT DISTINCT account_key FROM account_transactions WHERE import_snapshot_id = ?", (snapshot_id,)
        ).fetchall()
    ]

    conn.execute("DELETE FROM account_transactions WHERE import_snapshot_id = ?", (snapshot_id,))
    conn.execute("DELETE FROM import_snapshots WHERE id = ?", (snapshot_id,))

    for key in affected_keys:
        recompute_account_balances(conn, key, month_date)
    conn.commit()

    snap = conn.execute("SELECT * FROM monthly_snapshots WHERE date = ?", (month_date,)).fetchone()
    updated_balances = {key: snap[key] for key in affected_keys} if snap else {}
    net_worth = snap["net_worth"] if snap else None
    conn.close()
    return jsonify({"ok": True, "updated_balances": updated_balances, "net_worth": net_worth})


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
        prior = conn.execute("SELECT account_type FROM accounts WHERE key = ?", (key,)).fetchone()
        conn.execute("UPDATE accounts SET account_type = ? WHERE key = ?", (account_type, key))
        if prior and prior["account_type"] != account_type:
            recompute_net_worth(conn, dates=None)

    if "is_active" in data:
        conn.execute("UPDATE accounts SET is_active = ? WHERE key = ?", (1 if data.get("is_active") else 0, key))

    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/accounts/<key>", methods=["DELETE"])
def delete_account(key):
    """Delete an account, its transactions, and drop its column from monthly_snapshots.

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
    conn.execute("DELETE FROM account_transactions WHERE account_key = ?", (key,))
    existing_cols = [c[1] for c in conn.execute("PRAGMA table_info(monthly_snapshots)").fetchall()]
    if key in existing_cols:
        conn.execute(f'ALTER TABLE monthly_snapshots DROP COLUMN "{key}"')
    recompute_net_worth(conn, dates=None)
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/transactions")
def transactions():
    """Render the transactions page: saved import lines plus manual transactions.

    Returns:
        The rendered transactions.html template with each transaction line
        annotated with its month, source filename, and whether it was
        skipped (unassigned to an account) during import.
    """
    conn = get_db()
    rows = conn.execute("SELECT id, month_date, filename, lines FROM import_snapshots ORDER BY month_date").fetchall()
    manual_rows = conn.execute(
        "SELECT id, account_key, month_date, txn_date, description, amount, type "
        "FROM account_transactions WHERE source = 'manual' ORDER BY txn_date"
    ).fetchall()
    conn.close()

    accts_by_key = {a["key"]: a for a in get_all_accounts()}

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

    for r in manual_rows:
        acct = accts_by_key.get(r["account_key"])
        txns.append(
            {
                "id": f"manual-{r['id']}",
                "month": r["month_date"][:7],
                "date": r["txn_date"],
                "desc": r["description"] or ("Balance set" if r["type"] == "absolute" else "Manual entry"),
                "amount": r["amount"],
                "direction": None,
                "account_key": r["account_key"],
                "account_label": acct["label"] if acct else r["account_key"],
                "category_guess": None,
                "source": "manual",
                "filename": None,
                "skipped": False,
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
