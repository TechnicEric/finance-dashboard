"""Transaction/import history page and the months/transactions APIs."""

import json
from datetime import datetime

from flask import Blueprint, jsonify, render_template, request

from balances import parse_amount, recompute_account_balances
from db import get_all_accounts, get_db, month_end_date
from db_backup import TRANSACTION_TYPES

transactions_bp = Blueprint("transactions", __name__)

_IMPORT_SOURCED_ERROR = (
    "Import-sourced transactions can only be changed by editing the import in the Imported Statements panel."
)


@transactions_bp.route("/api/months/<month>", methods=["GET"])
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


@transactions_bp.route("/api/months/<month>", methods=["DELETE"])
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


@transactions_bp.route("/api/months/<month>/transactions", methods=["GET"])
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


@transactions_bp.route("/api/months/<month>/transactions", methods=["POST"])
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


@transactions_bp.route("/api/transactions/<int:txn_id>", methods=["PATCH"])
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


@transactions_bp.route("/api/transactions/<int:txn_id>", methods=["DELETE"])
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


@transactions_bp.route("/transactions")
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
