"""parsers.pdf_parser.extract_statement_lines - full-function behavior via a fake pdfplumber.

Real PDF bytes aren't worth authoring or checking in just to exercise this
parser's line-grouping/dollar-matching logic - monkeypatching `pdfplumber.open`
to return controlled fake page objects exercises the same code path faster
and without a new dependency.
"""

import pytest

import parsers.pdf_parser as pdf_parser
from parsers.pdf_parser import extract_statement_lines


def _word(text, top, x0):
    return {"text": text, "top": top, "x0": x0}


class FakePage:
    def __init__(self, text, words):
        self._text = text
        self._words = words

    def extract_text(self):
        return self._text

    def extract_words(self, keep_blank_chars=False, extra_attrs=None):
        return self._words


class FakePDF:
    def __init__(self, pages):
        self.pages = pages

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_pdfplumber_open(monkeypatch, fake_pdf):
    monkeypatch.setattr(pdf_parser.pdfplumber, "open", lambda _bytesio: fake_pdf)


def test_malformed_pdf_raises_value_error(monkeypatch):
    def _raise(_bytesio):
        raise Exception("truncated file")

    monkeypatch.setattr(pdf_parser.pdfplumber, "open", _raise)
    with pytest.raises(ValueError, match="Could not read PDF"):
        extract_statement_lines(b"not really a pdf")


def test_empty_text_page_returns_no_lines(monkeypatch):
    page = FakePage(text="", words=[])
    _patch_pdfplumber_open(monkeypatch, FakePDF([page]))
    assert extract_statement_lines(b"irrelevant") == []


def test_single_dollar_amount_line(monkeypatch):
    words = [
        _word("06/02", top=10, x0=0),
        _word("GROCERY", top=10, x0=50),
        _word("STORE", top=10, x0=110),
        _word("$12.34", top=10, x0=160),
    ]
    page = FakePage(text="Statement Period Jan 2026", words=words)
    _patch_pdfplumber_open(monkeypatch, FakePDF([page]))

    lines = extract_statement_lines(b"irrelevant")

    assert len(lines) == 1
    line = lines[0]
    assert line["amount"] == 12.34
    assert "GROCERY STORE" in line["desc"]
    assert line["date"] == "2026-06-02"  # fallback_year picked up from the statement-period text
    assert line["direction"] == "unknown"
    assert line["id"] == 0


def test_multiple_dollar_amounts_on_one_line_produce_one_result_each(monkeypatch):
    words = [
        _word("PAYMENT", top=10, x0=0),
        _word("$50.00", top=10, x0=80),
        _word("REFUND", top=10, x0=160),
        _word("$20.00", top=10, x0=240),
    ]
    page = FakePage(text="", words=words)
    _patch_pdfplumber_open(monkeypatch, FakePDF([page]))

    lines = extract_statement_lines(b"irrelevant")

    assert len(lines) == 2
    assert {line["amount"] for line in lines} == {50.00, 20.00}
    assert lines[0]["desc"] == lines[1]["desc"]


def test_skip_hint_regex_flags_balance_lines(monkeypatch):
    words = [
        _word("Ending", top=10, x0=0),
        _word("Balance", top=10, x0=60),
        _word("$500.00", top=10, x0=130),
    ]
    page = FakePage(text="", words=words)
    _patch_pdfplumber_open(monkeypatch, FakePDF([page]))

    lines = extract_statement_lines(b"irrelevant")

    assert len(lines) == 1
    assert lines[0]["skip_hint"] is True
