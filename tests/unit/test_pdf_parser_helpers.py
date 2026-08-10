"""parsers.pdf_parser's pure helpers: amount parsing and date extraction."""

import pytest

from parsers.pdf_parser import _extract_date, _parse_amount


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("$1,234.56", 1234.56),
        ("(12.00)", -12.0),
        ("-$5.00", -5.0),
        ("+$3,260.97", 3260.97),
    ],
)
def test_parse_amount_valid(raw, expected):
    assert _parse_amount(raw) == pytest.approx(expected)


def test_extract_date_numeric_no_year_uses_fallback():
    assert _extract_date("06/02 GROCERY STORE $12.34", fallback_year=2026) == "2026-06-02"


def test_extract_date_numeric_two_digit_year_expands():
    assert _extract_date("06/02/26 GROCERY STORE $12.34", fallback_year=2020) == "2026-06-02"


def test_extract_date_numeric_four_digit_year():
    assert _extract_date("06/02/2026 GROCERY STORE $12.34", fallback_year=2020) == "2026-06-02"


def test_extract_date_month_name_with_year():
    assert _extract_date("Jun 2, 2026 GROCERY STORE $12.34", fallback_year=2020) == "2026-06-02"


def test_extract_date_month_name_no_year_uses_fallback():
    assert _extract_date("June 2 GROCERY STORE $12.34", fallback_year=2026) == "2026-06-02"


def test_extract_date_no_match_returns_none():
    assert _extract_date("GROCERY STORE $12.34", fallback_year=2026) is None
