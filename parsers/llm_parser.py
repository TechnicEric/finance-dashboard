import io
import json
import os
import re

import anthropic
import pdfplumber

MODEL = "claude-haiku-4-5-20251001"
MAX_CHARS_PER_CALL = 60_000
MAX_OUTPUT_TOKENS = 8192

# Contiguous digit runs of 6+ (no separators) — catches unmasked account/routing
# numbers printed as a single token, without touching separator-based dates/phones.
_DIGIT_RUN_RE = re.compile(r"(?<!\d)\d{6,}(?!\d)")


class LLMExtractionError(Exception):
    """Raised when the LLM path can't be used or fails; caller falls back to pdf_parser.py."""


def is_llm_configured() -> bool:
    """Return whether an Anthropic API key is available for the LLM parsing path."""
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def _redact(text: str) -> str:
    """Mask unmasked account/routing-style digit runs (6+ digits) before sending text to the LLM."""
    return _DIGIT_RUN_RE.sub(lambda m: f"[ACCT ...{m.group(0)[-4:]}]", text)


def _extract_page_texts(pdf_bytes: bytes):
    """Extract redacted text per page from a PDF.

    Args:
        pdf_bytes: Raw bytes of the PDF file.

    Returns:
        A list of (page_number, redacted_text) tuples for pages with text.

    Raises:
        LLMExtractionError: If the PDF can't be opened or read.
    """
    pages = []
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for n, page in enumerate(pdf.pages, start=1):
                text = page.extract_text(layout=True) or page.extract_text() or ""
                if text.strip():
                    pages.append((n, _redact(text)))
    except Exception as e:
        raise LLMExtractionError(f"could not read PDF: {e}") from e
    return pages


def _chunk_pages(pages, max_chars):
    """Group (page_number, text) pairs into chunks no larger than `max_chars` each.

    Args:
        pages: Iterable of (page_number, text) tuples, e.g. from `_extract_page_texts`.
        max_chars: Maximum total character length per yielded chunk.

    Yields:
        Lists of (page_number, text) tuples, each within the `max_chars` budget.
    """
    chunk, size = [], 0
    for n, text in pages:
        if chunk and size + len(text) > max_chars:
            yield chunk
            chunk, size = [], 0
        chunk.append((n, text))
        size += len(text)
    if chunk:
        yield chunk


TRANSACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "transactions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "page": {"type": "integer"},
                    "date": {
                        "type": ["string", "null"],
                        "description": "ISO 8601 YYYY-MM-DD if present, inferring year from statement period text if needed; else null",
                    },
                    "description": {"type": "string"},
                    "amount": {"type": "number", "description": "Always positive; sign carried in direction"},
                    "direction": {"type": "string", "enum": ["debit", "credit", "unknown"]},
                    "category_guess": {
                        "type": ["string", "null"],
                        "description": "Short lowercase guess, e.g. 'groceries', 'subscriptions', 'salary', 'transfer'",
                    },
                    "skip": {
                        "type": "boolean",
                        "description": "true if a balance/summary/header/footer line rather than a real transaction",
                    },
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                },
                "required": [
                    "page",
                    "date",
                    "description",
                    "amount",
                    "direction",
                    "category_guess",
                    "skip",
                    "confidence",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": ["transactions"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You extract individual transaction line items from a bank, credit \
card, or brokerage statement. You are given raw text extracted via pdfplumber (spacing/\
alignment may be imperfect); some digit sequences have already been redacted to \
"[ACCT ...XXXX]" for privacy — ignore those, they are not transaction amounts.

For each real transaction (purchase, withdrawal, deposit, transfer, dividend, fee, \
payment, etc.) emit one JSON object. Do NOT silently drop ambiguous lines — if a line \
looks like a summary/balance/header line (e.g. "Beginning balance", "Ending balance", \
"Total for this period", "Available credit", "Page X of Y") rather than a real \
transaction, still include it but set skip=true, so a human can double check.

direction: "debit" for money leaving the account (purchases, withdrawals, fees, \
payments made, buys), "credit" for money entering (deposits, refunds, payments \
received, dividends, sells). "unknown" only if genuinely undeterminable.

date: ISO 8601 (YYYY-MM-DD), inferring year from the statement period/header text \
elsewhere in the input if not on the line itself. null if no date at all.

Return strict JSON only, matching the provided schema — no prose, no markdown fences."""


def _call_llm(client, page_text_blob: str) -> list:
    """Send one chunk of statement text to the model and return its parsed transactions.

    Args:
        client: An `anthropic.Anthropic` client instance.
        page_text_blob: Redacted page text for one or more pages, concatenated
            with page markers.

    Returns:
        The list of transaction dicts from the model's `transactions` field.

    Raises:
        LLMExtractionError: If the API call fails, the model refuses or
            truncates its output, or the response can't be parsed.
    """
    try:
        response = client.messages.create(
            model=MODEL,
            max_tokens=MAX_OUTPUT_TOKENS,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": page_text_blob}],
            output_config={"format": {"type": "json_schema", "schema": TRANSACTION_SCHEMA}},
        )
    except Exception as e:
        raise LLMExtractionError(f"Anthropic request failed: {e}") from e

    if response.stop_reason == "refusal":
        raise LLMExtractionError("model declined to process this statement")
    if response.stop_reason == "max_tokens":
        raise LLMExtractionError("output truncated — reduce MAX_CHARS_PER_CALL")

    try:
        text = next(b.text for b in response.content if b.type == "text")
        return json.loads(text)["transactions"]
    except Exception as e:
        raise LLMExtractionError(f"could not parse model output: {e}") from e


def extract_statement_lines_llm(pdf_bytes: bytes) -> list:
    """Extract transaction lines from a PDF statement using the Anthropic API.

    Redacts account-number-like digit runs before sending text to the model,
    chunking large statements across multiple calls as needed.

    Args:
        pdf_bytes: Raw bytes of the uploaded PDF file.

    Returns:
        The same line-item shape as `pdf_parser.extract_statement_lines`, plus
        `date`/`direction`/`category_guess`/`confidence`, with `source="llm"`.

    Raises:
        LLMExtractionError: On any failure (no extractable text, API error,
            or unparseable response) — caller is expected to catch this and
            fall back to the heuristic parser.
    """
    pages = _extract_page_texts(pdf_bytes)
    if not pages:
        raise LLMExtractionError("no extractable text")

    client = anthropic.Anthropic()
    all_transactions = []
    for chunk_pages in _chunk_pages(pages, MAX_CHARS_PER_CALL):
        blob = "\n".join(f"--- PAGE {n} ---\n{text}" for n, text in chunk_pages)
        all_transactions.extend(_call_llm(client, blob))

    lines = []
    for i, t in enumerate(all_transactions):
        direction = t.get("direction") if t.get("direction") in ("debit", "credit") else "unknown"
        amount = abs(float(t["amount"]))
        sign = "-" if direction == "debit" else ("+" if direction == "credit" else "")
        lines.append(
            {
                "id": i,
                "desc": (t.get("description") or "")[:200],
                "amount": amount,
                "raw": f"{sign}${amount:,.2f}",
                "page": t.get("page"),
                "source": "llm",
                "skip_hint": bool(t.get("skip")),
                "date": t.get("date"),
                "direction": direction,
                "category_guess": t.get("category_guess"),
                "confidence": t.get("confidence"),
            }
        )
    return lines
