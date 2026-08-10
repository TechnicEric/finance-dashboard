"""CSV export and full-database JSON backup/restore."""

import csv
import io
import json
import shutil
import sqlite3
from datetime import datetime

from flask import Blueprint, Response, render_template, request

import db
from db import all_snapshots, get_all_accounts, get_db, get_months_data
from db_backup import dump_database, restore_database, validate_payload

backups_bp = Blueprint("backups", __name__)


@backups_bp.route("/export")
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
    if not db.DB_PATH.exists() or db.DB_PATH.stat().st_size == 0:
        return None
    backup_dir = db.DB_PATH.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = backup_dir / f"{db.DB_PATH.stem}-pre-import-{ts}{db.DB_PATH.suffix}"
    shutil.copy2(db.DB_PATH, dest)
    return dest


@backups_bp.route("/backups")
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


@backups_bp.route("/backups/restore", methods=["POST"])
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
    conn = sqlite3.connect(db.DB_PATH, isolation_level=None)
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
