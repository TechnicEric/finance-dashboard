import io
import re

import pdfplumber

# Matches signed or unsigned dollar amounts: - $647.31 / +$3,260.97 / $9,373.76 / (647.31)
DOLLAR_RE = re.compile(r"[-+]?\s*\$[\d,]{1,12}\.\d{2}|\([\d,]{1,12}\.\d{2}\)")

SKIP_HINT_RE = re.compile(
    r"\b(closing|opening|beginning|ending|previous|new)\s+balance\b"
    r"|\ball accounts\b"
    r"|\btotal\s+(for\s+this\s+period|payments?|purchases?)\b"
    r"|\bminimum\s+payment\b"
    r"|\bavailable\s+(credit|balance)\b"
    r"|\bamount\s+due\b"
    r"|\bpage\s+\d+\s+of\s+\d+\b"
    r"|\bstatement\s+period\b"
    r"|\baccount\s+summary\b",
    re.IGNORECASE,
)

PAREN_NEG_RE = re.compile(r"^\((.+)\)$")

# MM/DD or MM/DD/YY(YY) — the common numeric date format on bank/CC statements.
_DATE_NUMERIC_RE = re.compile(r"(?<!\d)(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?(?!\d)")

_MONTH_ABBR = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
# "Jun 2" / "Jun 2, 2026" / "June 2 2026" — the format Apple Card / Robinhood tend to use.
_DATE_MONTHNAME_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:,?\s*(\d{4}))?\b",
    re.IGNORECASE,
)

# First bare 4-digit year found anywhere in the statement — used to fill in a
# year for lines whose date has none (e.g. "06/02" with no "/2026").
_YEAR_RE = re.compile(r"\b(20\d{2}|19\d{2})\b")


def _extract_date(line_text: str, fallback_year) -> str | None:
    """Find a numeric or month-name date in a line of statement text.

    Args:
        line_text: A single logical line of extracted PDF text.
        fallback_year: Year to use when the matched date has none (e.g. "06/02").

    Returns:
        The date as "YYYY-MM-DD", or None if no date could be found.
    """
    m = _DATE_NUMERIC_RE.search(line_text)
    if m:
        month, day, year = int(m.group(1)), int(m.group(2)), m.group(3)
        if year:
            year = int(year)
            if year < 100:
                year += 2000
        else:
            year = fallback_year
        if year and 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"

    m = _DATE_MONTHNAME_RE.search(line_text)
    if m:
        month = _MONTH_ABBR.get(m.group(1).lower())
        day = int(m.group(2))
        year = int(m.group(3)) if m.group(3) else fallback_year
        if month and year and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"

    return None


def _parse_amount(raw: str) -> float:
    """Parse a currency string like "$1,234.56" or "(12.00)" into a signed float."""
    s = raw.strip()
    negative = s.startswith("-") or bool(PAREN_NEG_RE.match(s))
    s = PAREN_NEG_RE.sub(r"\1", s)
    s = re.sub(r"[+\-\s$,]", "", s)
    val = float(s)
    return -val if negative else val


def extract_statement_lines(pdf_bytes: bytes) -> list[dict]:
    """Extract transaction lines from a bank/credit-card PDF statement.

    Scans each page for a fallback year, then extracts dollar-amount lines
    page by page via `_extract_page`.

    Args:
        pdf_bytes: Raw bytes of the uploaded PDF file.

    Returns:
        A list of dicts, one per detected transaction line, each with keys
        like `desc`, `amount`, `date`, `direction`, and `category_guess`.

    Raises:
        ValueError: If the PDF can't be opened or read.
    """
    results = []
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            fallback_year = None
            for page in pdf.pages:
                text = page.extract_text() or ""
                m = _YEAR_RE.search(text)
                if m:
                    fallback_year = int(m.group(1))
                    break

            for page_num, page in enumerate(pdf.pages, start=1):
                _extract_page(page, page_num, results, fallback_year)
    except Exception as e:
        raise ValueError(f"Could not read PDF: {e}") from e

    for i, r in enumerate(results):
        r["id"] = i
    return results


def _extract_page(page, page_num: int, results: list, fallback_year=None):
    """Find dollar-amount lines on one PDF page and append parsed line dicts to `results`.

    Groups words into logical lines by y-coordinate, then for each line
    containing a dollar amount, derives a description (line text with the
    amounts removed) and a date, and appends one result dict per amount found.

    Args:
        page: A pdfplumber page object to scan.
        page_num: 1-based page number, recorded on each appended result.
        results: List to append extracted line dicts to (mutated in place).
        fallback_year: Year to use for dates that don't include one.
    """
    words = page.extract_words(keep_blank_chars=False, extra_attrs=["top"])
    if not words:
        return

    # Group words into logical lines by y-coordinate (3pt tolerance)
    lines: list[list[dict]] = []
    current: list[dict] = []
    current_bucket = None
    for w in sorted(words, key=lambda x: (round(x["top"] / 3), x["x0"])):
        bucket = round(w["top"] / 3)
        if current_bucket is None or bucket != current_bucket:
            if current:
                lines.append(current)
            current, current_bucket = [w], bucket
        else:
            current.append(w)
    if current:
        lines.append(current)

    for line in lines:
        line_text = " ".join(w["text"] for w in line)
        matches = list(DOLLAR_RE.finditer(line_text))
        if not matches:
            continue

        # Description = line text with all dollar matches removed
        desc = DOLLAR_RE.sub("", line_text)
        # Clean up leftover punctuation artifacts and collapse whitespace
        desc = re.sub(r"\s{2,}", " ", desc).strip().strip("|:-")
        desc = desc[:200]

        date = _extract_date(line_text, fallback_year)

        for m in matches:
            raw = m.group().strip()
            try:
                amount = abs(_parse_amount(raw))
            except ValueError:
                continue
            stripped = raw.strip()
            if stripped.startswith("-") or PAREN_NEG_RE.match(stripped):
                direction = "debit"
            elif stripped.startswith("+"):
                direction = "credit"
            else:
                direction = "unknown"
            results.append(
                {
                    "desc": desc,
                    "amount": amount,
                    "raw": raw,
                    "page": page_num,
                    "source": "text",
                    "skip_hint": bool(SKIP_HINT_RE.search(desc)),
                    "date": date,
                    "direction": direction,
                    "category_guess": None,
                    "confidence": None,
                }
            )
