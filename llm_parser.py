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
    """Raised whenever the LLM path can't be used or fails; caller falls back to the
    regex heuristic in pdf_parser.py."""


def is_llm_configured() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def _redact(text: str) -> str:
    return _DIGIT_RUN_RE.sub(lambda m: f"[ACCT ...{m.group(0)[-4:]}]", text)


def _extract_page_texts(pdf_bytes: bytes):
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
    """Returns the same line-item shape as pdf_parser.extract_statement_lines, plus
    date/direction/category_guess/confidence, with source="llm".
    Raises LLMExtractionError on any failure — caller is expected to catch and fall
    back to the heuristic parser."""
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
