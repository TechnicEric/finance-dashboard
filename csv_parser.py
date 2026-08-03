import csv
import io
import re

PAREN_NEG_RE = re.compile(r"^\((.+)\)$")

DESC_ALIASES = ["merchant", "description", "payee", "name", "memo"]
DATE_ALIASES = ["transaction date", "date", "trans date", "posted date", "post date"]
CATEGORY_ALIASES = ["category"]
AMOUNT_ALIASES = ["amount", "amount (usd)"]
DEBIT_ALIASES = ["debit", "debits"]
CREDIT_ALIASES = ["credit", "credits"]

_DATE_FORMATS = ["%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%Y/%m/%d"]


def _find_column(fieldnames_lower: dict, aliases: list[str]) -> str | None:
    """Return the original column name matching the first alias found, if any."""
    for alias in aliases:
        if alias in fieldnames_lower:
            return fieldnames_lower[alias]
    return None


def _parse_money(raw: str) -> float:
    """Parse a currency string like "$1,234.56" or "(12.00)" into a signed float."""
    s = raw.strip()
    negative = s.startswith("-") or bool(PAREN_NEG_RE.match(s))
    s = PAREN_NEG_RE.sub(r"\1", s)
    s = re.sub(r"[+\-\s$,]", "", s)
    if not s:
        raise ValueError("empty amount")
    val = float(s)
    return -val if negative else val


def _parse_date(raw: str):
    """Parse a date string in any of the supported formats into "YYYY-MM-DD", or None."""
    s = raw.strip()
    if not s:
        return None
    import datetime as _datetime

    for fmt in _DATE_FORMATS:
        try:
            return _datetime.datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def extract_statement_lines_csv(csv_bytes: bytes) -> list[dict]:
    """Extract transaction lines from a bank/credit-card CSV export.

    Detects description, date, and amount (or separate debit/credit) columns
    by alias matching, then parses each row into a normalized line dict.

    Args:
        csv_bytes: Raw bytes of the uploaded CSV file.

    Returns:
        A list of dicts, one per detected transaction line, each with keys
        like `desc`, `amount`, `date`, `direction`, and `category_guess`.

    Raises:
        ValueError: If the CSV can't be decoded, or if no recognizable
            Date/Description/Amount columns are found.
    """
    try:
        text = csv_bytes.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        fieldnames = reader.fieldnames or []
    except Exception as e:
        raise ValueError(f"Could not read CSV: {e}") from e

    fieldnames_lower = {fn.strip().lower(): fn for fn in fieldnames}

    desc_col = _find_column(fieldnames_lower, DESC_ALIASES)
    date_col = _find_column(fieldnames_lower, DATE_ALIASES)
    category_col = _find_column(fieldnames_lower, CATEGORY_ALIASES)
    amount_col = _find_column(fieldnames_lower, AMOUNT_ALIASES)
    debit_col = _find_column(fieldnames_lower, DEBIT_ALIASES)
    credit_col = _find_column(fieldnames_lower, CREDIT_ALIASES)

    if not desc_col or not date_col or not (amount_col or debit_col or credit_col):
        raise ValueError("Could not detect Date/Description/Amount columns in this CSV.")

    results = []
    for row in reader:
        try:
            direction = "unknown"
            amount = None

            if amount_col:
                value = _parse_money(row.get(amount_col, ""))
                direction = "credit" if value < 0 else "debit"
                amount = abs(value)
            else:
                debit_raw = (row.get(debit_col, "") or "").strip() if debit_col else ""
                credit_raw = (row.get(credit_col, "") or "").strip() if credit_col else ""
                if debit_raw:
                    try:
                        amount = abs(_parse_money(debit_raw))
                        direction = "debit"
                    except ValueError:
                        amount = None
                if amount is None and credit_raw:
                    try:
                        amount = abs(_parse_money(credit_raw))
                        direction = "credit"
                    except ValueError:
                        amount = None

            if amount is None:
                continue

            desc = (row.get(desc_col, "") or "").strip()[:200]
            date = _parse_date(row.get(date_col, "") or "")
            category_guess = (row.get(category_col, "") or "").strip().lower() or None if category_col else None
            sign = "-" if direction == "credit" else ""

            results.append(
                {
                    "desc": desc,
                    "amount": amount,
                    "raw": f"{sign}${amount:,.2f}",
                    "page": None,
                    "source": "csv",
                    "skip_hint": False,
                    "date": date,
                    "direction": direction,
                    "category_guess": category_guess,
                    "confidence": None,
                }
            )
        except Exception:
            continue

    for i, r in enumerate(results):
        r["id"] = i
    return results
