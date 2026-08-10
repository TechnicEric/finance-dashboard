"""parsers.csv_parser's pure helpers: money parsing, date parsing, column-alias detection."""

import pytest

from parsers.csv_parser import _find_column, _parse_date, _parse_money


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("$1,234.56", 1234.56),
        ("(12.00)", -12.0),
        ("-5.00", -5.0),
        ("100", 100.0),
        ("  $42.00  ", 42.0),
    ],
)
def test_parse_money_valid(raw, expected):
    assert _parse_money(raw) == pytest.approx(expected)


def test_parse_money_empty_raises():
    with pytest.raises(ValueError):
        _parse_money("")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("01/15/2024", "2024-01-15"),
        ("01/15/24", "2024-01-15"),
        ("2024-01-15", "2024-01-15"),
        ("2024/01/15", "2024-01-15"),
    ],
)
def test_parse_date_valid(raw, expected):
    assert _parse_date(raw) == expected


@pytest.mark.parametrize("raw", ["not a date", "13/45/2024"])
def test_parse_date_unparseable_returns_none(raw):
    assert _parse_date(raw) is None


def test_parse_date_empty_returns_none():
    assert _parse_date("") is None


def test_find_column_match_found():
    fieldnames_lower = {"transaction date": "Transaction Date", "amount": "Amount"}
    assert _find_column(fieldnames_lower, ["date", "trans date", "transaction date"]) == "Transaction Date"


def test_find_column_no_match():
    fieldnames_lower = {"amount": "Amount"}
    assert _find_column(fieldnames_lower, ["date", "trans date"]) is None
