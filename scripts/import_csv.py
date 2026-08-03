"""One-time import of finances.csv into SQLite."""

import csv
import sqlite3
from datetime import datetime
from pathlib import Path

CSV_PATH = Path("/Users/eromano/Documents/finances/finances.csv")
DB_PATH = Path(__file__).parent.parent / "data" / "finances.db"


def parse_money(val: str):
    """Parse a currency string like "$1,234.56" into a float, or None if blank/unparseable."""
    if not val or val.strip() in ("?", ""):
        return None
    cleaned = val.strip().replace("$", "").replace(",", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_date(val: str):
    """Parse a "Mon-YY"/"Mon-YYYY" date string into "YYYY-MM-01", or None if unparseable."""
    val = val.strip()
    for fmt in ("%b-%y", "%b-%Y"):
        try:
            dt = datetime.strptime(val, fmt)
            return dt.strftime("%Y-%m-01")
        except ValueError:
            continue
    return None


def create_schema(conn: sqlite3.Connection):
    """Create the (legacy, fixed-column) monthly_snapshots table if it doesn't exist.

    Args:
        conn: An open sqlite3 connection.
    """
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS monthly_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL UNIQUE,
            salary REAL,
            rent REAL,
            checking REAL,
            saving REAL,
            k401 REAL,
            roth REAL,
            hsa REAL,
            robinhood REAL,
            crypto REAL,
            car REAL,
            net_worth REAL,
            career_label TEXT
        );
    """)
    conn.commit()


def import_csv(conn: sqlite3.Connection):
    """Import rows from the hardcoded `CSV_PATH` into monthly_snapshots.

    Args:
        conn: An open sqlite3 connection with the schema already created.

    Returns:
        A tuple of (inserted_count, skipped_count), where rows are skipped
        when their date column can't be parsed.
    """
    inserted = 0
    skipped = 0
    current_label = None

    with open(CSV_PATH, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        next(reader)  # skip header row

        for row in reader:
            if len(row) < 13:
                continue

            label_col = row[0].strip()
            date_col = row[1].strip()

            if label_col:
                current_label = label_col

            date = parse_date(date_col)
            if not date:
                skipped += 1
                continue

            conn.execute(
                """INSERT OR REPLACE INTO monthly_snapshots
                   (date, salary, rent, checking, saving, k401, roth, hsa,
                    robinhood, crypto, car, net_worth, career_label)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    date,
                    parse_money(row[2]),  # salary
                    parse_money(row[3]),  # rent
                    parse_money(row[4]),  # checking
                    parse_money(row[5]),  # saving
                    parse_money(row[6]),  # 401k
                    parse_money(row[7]),  # roth
                    parse_money(row[8]),  # hsa
                    parse_money(row[9]),  # robinhood
                    parse_money(row[10]),  # crypto
                    parse_money(row[11]),  # car
                    parse_money(row[12]),  # net_worth
                    current_label,
                ),
            )
            inserted += 1

    conn.commit()
    return inserted, skipped


if __name__ == "__main__":
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    create_schema(conn)
    inserted, skipped = import_csv(conn)

    # Verify
    row = conn.execute("SELECT COUNT(*), MAX(date), MAX(net_worth) FROM monthly_snapshots").fetchone()
    conn.close()

    print(f"Imported {inserted} rows ({skipped} skipped)")
    print(f"Total rows in DB: {row[0]}")
    print(f"Latest date: {row[1]}")
    print(f"Latest net worth: ${row[2]:,.2f}")
