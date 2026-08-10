"""parsers.llm_parser's pure/no-network helpers: redaction, config check, chunking."""

from parsers.llm_parser import MAX_CHARS_PER_CALL, _chunk_pages, _redact, is_llm_configured


def test_redact_masks_contiguous_six_plus_digit_run():
    assert _redact("Account 123456789 balance") == "Account [ACCT ...6789] balance"


def test_redact_leaves_short_digit_runs_alone():
    """Known limitation: fewer than 6 contiguous digits are not redacted."""
    assert _redact("Store #12345") == "Store #12345"


def test_redact_leaves_separator_formatted_numbers_alone():
    """Known limitation: separator-formatted account numbers aren't caught by the digit-run regex."""
    assert _redact("Card 1234-5678-9012") == "Card 1234-5678-9012"


def test_redact_leaves_comma_formatted_dollar_amounts_alone():
    """Comma grouping breaks the contiguous-digit-run match, so typical statement amounts survive."""
    assert _redact("Total $123,456.78 due") == "Total $123,456.78 due"


def test_redact_known_limitation_large_amount_without_commas():
    """A 6+ digit whole-dollar amount with no comma grouping looks like an account number and gets redacted too."""
    assert _redact("Total $123456.78 due") == "Total $[ACCT ...3456].78 due"


def test_is_llm_configured_true_when_key_set(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key")
    assert is_llm_configured() is True


def test_is_llm_configured_false_when_key_unset(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert is_llm_configured() is False


def test_chunk_pages_single_small_page_one_chunk():
    pages = [(1, "short text")]
    chunks = list(_chunk_pages(pages, MAX_CHARS_PER_CALL))
    assert len(chunks) == 1
    assert chunks[0] == [(1, "short text")]


def test_chunk_pages_splits_when_exceeding_max_chars():
    pages = [(1, "a" * 40), (2, "b" * 40), (3, "c" * 40)]
    chunks = list(_chunk_pages(pages, max_chars=60))
    assert len(chunks) > 1
    for chunk in chunks:
        assert sum(len(text) for _, text in chunk) <= 60 or len(chunk) == 1
    # page numbers preserved, in order, across all chunks
    all_page_nums = [n for chunk in chunks for n, _ in chunk]
    assert all_page_nums == [1, 2, 3]
