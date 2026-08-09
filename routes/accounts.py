"""Account list/management page and account CRUD API."""

import re

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from balances import recompute_net_worth
from db import get_all_accounts, get_db, get_months_data
from db_backup import ACCOUNT_TYPES, EXTRA_COLORS, SEED_COLORS

accounts_bp = Blueprint("accounts", __name__)


@accounts_bp.route("/accounts")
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


@accounts_bp.route("/accounts", methods=["POST"])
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
    all_colors = list(SEED_COLORS.values()) + EXTRA_COLORS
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
    return redirect(url_for("accounts.accounts"))


@accounts_bp.route("/api/accounts/<key>", methods=["PATCH"])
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


@accounts_bp.route("/api/accounts/<key>", methods=["DELETE"])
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
