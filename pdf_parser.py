import io
import re

import pdfplumber

# Matches signed or unsigned dollar amounts: - $647.31 / +$3,260.97 / $9,373.76 / (647.31)
DOLLAR_RE = re.compile(r'[-+]?\s*\$[\d,]{1,12}\.\d{2}|\([\d,]{1,12}\.\d{2}\)')

SKIP_HINT_RE = re.compile(
    r'\b(closing|opening|beginning|ending)\s+balance\b|\ball accounts\b',
    re.IGNORECASE,
)

PAREN_NEG_RE = re.compile(r'^\((.+)\)$')


def _parse_amount(raw: str) -> float:
    s = raw.strip()
    negative = s.startswith('-') or bool(PAREN_NEG_RE.match(s))
    s = PAREN_NEG_RE.sub(r'\1', s)
    s = re.sub(r'[+\-\s$,]', '', s)
    val = float(s)
    return -val if negative else val


def extract_statement_lines(pdf_bytes: bytes) -> list[dict]:
    results = []
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for page_num, page in enumerate(pdf.pages, start=1):
                _extract_page(page, page_num, results)
    except Exception as e:
        raise ValueError(f"Could not read PDF: {e}") from e

    for i, r in enumerate(results):
        r["id"] = i
    return results


def _extract_page(page, page_num: int, results: list):
    words = page.extract_words(keep_blank_chars=False, extra_attrs=['top'])
    if not words:
        return

    # Group words into logical lines by y-coordinate (3pt tolerance)
    lines: list[list[dict]] = []
    current: list[dict] = []
    current_bucket = None
    for w in sorted(words, key=lambda x: (round(x['top'] / 3), x['x0'])):
        bucket = round(w['top'] / 3)
        if current_bucket is None or bucket != current_bucket:
            if current:
                lines.append(current)
            current, current_bucket = [w], bucket
        else:
            current.append(w)
    if current:
        lines.append(current)

    for line in lines:
        line_text = ' '.join(w['text'] for w in line)
        matches = list(DOLLAR_RE.finditer(line_text))
        if not matches:
            continue

        # Description = line text with all dollar matches removed
        desc = DOLLAR_RE.sub('', line_text)
        # Clean up leftover punctuation artifacts and collapse whitespace
        desc = re.sub(r'\s{2,}', ' ', desc).strip().strip('|:-')
        desc = desc[:200]

        for m in matches:
            raw = m.group().strip()
            try:
                amount = abs(_parse_amount(raw))
            except ValueError:
                continue
            results.append({
                "desc": desc,
                "amount": amount,
                "raw": raw,
                "page": page_num,
                "source": "text",
                "skip_hint": bool(SKIP_HINT_RE.search(desc)),
                "date": None,
                "direction": None,
                "category_guess": None,
                "confidence": None,
            })
