"""parsers.llm_parser - _call_llm and extract_statement_lines_llm, with a fake Anthropic client.

Never makes a real network call: `anthropic.Anthropic` and its `.messages.create`
are always replaced with in-memory fakes.
"""

import json

import pytest

import parsers.llm_parser as llm_parser
from parsers.llm_parser import LLMExtractionError, _call_llm, extract_statement_lines_llm


class FakeTextBlock:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class FakeResponse:
    def __init__(self, stop_reason, content):
        self.stop_reason = stop_reason
        self.content = content


class FakeMessages:
    def __init__(self, response_or_factory):
        self._response_or_factory = response_or_factory

    def create(self, **kwargs):
        if callable(self._response_or_factory):
            return self._response_or_factory(**kwargs)
        return self._response_or_factory


class FakeClient:
    def __init__(self, response_or_factory):
        self.messages = FakeMessages(response_or_factory)


class FakePage:
    def __init__(self, text):
        self._text = text

    def extract_text(self, layout=False):
        return self._text


class FakePDF:
    def __init__(self, pages):
        self.pages = pages

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_call_llm_success():
    response = FakeResponse("end_turn", [FakeTextBlock(json.dumps({"transactions": [{"foo": "bar"}]}))])
    result = _call_llm(FakeClient(response), "blob")
    assert result == [{"foo": "bar"}]


def test_call_llm_refusal_raises():
    response = FakeResponse("refusal", [])
    with pytest.raises(LLMExtractionError, match="declined"):
        _call_llm(FakeClient(response), "blob")


def test_call_llm_max_tokens_raises():
    response = FakeResponse("max_tokens", [])
    with pytest.raises(LLMExtractionError, match="truncated"):
        _call_llm(FakeClient(response), "blob")


def test_call_llm_missing_text_block_raises():
    response = FakeResponse("end_turn", [])
    with pytest.raises(LLMExtractionError, match="could not parse"):
        _call_llm(FakeClient(response), "blob")


def test_call_llm_malformed_json_raises():
    response = FakeResponse("end_turn", [FakeTextBlock("not json")])
    with pytest.raises(LLMExtractionError, match="could not parse"):
        _call_llm(FakeClient(response), "blob")


def test_call_llm_request_exception_is_wrapped():
    def _raise(**kwargs):
        raise RuntimeError("network down")

    with pytest.raises(LLMExtractionError, match="Anthropic request failed"):
        _call_llm(FakeClient(_raise), "blob")


def test_extract_statement_lines_llm_no_extractable_text_raises_before_calling_api(monkeypatch):
    monkeypatch.setattr(llm_parser.pdfplumber, "open", lambda _bytesio: FakePDF([FakePage("")]))
    call_count = {"n": 0}

    def fake_anthropic_ctor():
        call_count["n"] += 1
        return FakeClient(None)

    monkeypatch.setattr(llm_parser.anthropic, "Anthropic", fake_anthropic_ctor)

    with pytest.raises(LLMExtractionError, match="no extractable text"):
        extract_statement_lines_llm(b"irrelevant")
    assert call_count["n"] == 0


def test_extract_statement_lines_llm_chunks_across_multiple_calls_and_renumbers_ids(monkeypatch):
    """Two oversized pages force _chunk_pages into two separate API calls; ids must end up 0..N-1 globally."""
    monkeypatch.setattr(
        llm_parser.pdfplumber, "open", lambda _bytesio: FakePDF([FakePage("A" * 40_000), FakePage("B" * 40_000)])
    )

    call_count = {"n": 0}

    def fake_create(**kwargs):
        call_count["n"] += 1
        txn = {
            "page": call_count["n"],
            "date": "2024-01-15",
            "description": f"txn from call {call_count['n']}",
            "amount": 10.0 * call_count["n"],
            "direction": "debit",
            "category_guess": None,
            "skip": False,
            "confidence": "high",
        }
        return FakeResponse("end_turn", [FakeTextBlock(json.dumps({"transactions": [txn]}))])

    monkeypatch.setattr(llm_parser.anthropic, "Anthropic", lambda: FakeClient(fake_create))

    lines = extract_statement_lines_llm(b"irrelevant")

    assert call_count["n"] == 2  # confirms two chunks really triggered two separate calls
    assert [line["id"] for line in lines] == [0, 1]  # renumbered globally, not restarted per chunk
    assert lines[0]["amount"] == 10.0
    assert lines[1]["amount"] == 20.0
