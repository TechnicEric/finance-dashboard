"""Statement upload/preview and saved import-snapshot APIs."""

import json
from datetime import datetime

from flask import Blueprint, jsonify, request

from balances import recompute_account_balances
from db import get_all_accounts, get_db, month_end_date
from parsers.csv_parser import extract_statement_lines_csv
from parsers.llm_parser import LLMExtractionError, extract_statement_lines_llm, is_llm_configured
from parsers.pdf_parser import extract_statement_lines

imports_bp = Blueprint("imports", __name__)


@imports_bp.route("/api/statement-previews", methods=["POST"])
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


@imports_bp.route("/api/import-snapshots", methods=["POST"])
def create_import_snapshot():
    """Save a previewed statement import as a permanent import_snapshots row.

    Also inserts one `account_transactions` row (source='import') per
    assigned (non-"__skip__") line, auto-creating the month's
    monthly_snapshots row if needed, then recomputes every affected account's
    cached balances forward from this month. Each line's `type` controls
    whether it's added on top of the running balance ('delta', the default)
    or replaces it outright ('absolute') - e.g. for a statement that reports
    a single ending balance rather than a list of transactions.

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
        txn_type = "absolute" if line.get("type") == "absolute" else "delta"
        conn.execute(
            "INSERT INTO account_transactions "
            "(account_key, month_date, txn_date, description, amount, type, source, import_snapshot_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'import', ?, ?)",
            (key, date_str, line.get("date") or date_str, line.get("desc"), amount, txn_type, import_id, now),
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


@imports_bp.route("/api/import-snapshots")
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


@imports_bp.route("/api/import-snapshots/<int:snapshot_id>", methods=["DELETE"])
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
