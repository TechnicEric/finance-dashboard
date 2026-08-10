"""balances.evaluate_formula / balances.parse_amount - pure string-to-float parsers."""

import pytest

from balances import evaluate_formula, parse_amount


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("100+50-20", 130.0),
        ("100", 100.0),
        ("$1,200.50+3.25", 1203.75),
        ("  100 + 50  ", 150.0),
        ("-50", -50.0),
    ],
)
def test_evaluate_formula_valid(raw, expected):
    assert evaluate_formula(raw) == pytest.approx(expected)


@pytest.mark.parametrize("raw", ["abc", "", "1..2", "1+", "100++50"])
def test_evaluate_formula_invalid(raw):
    assert evaluate_formula(raw) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("$1,234.56", 1234.56),
        ("100+50-20", 130.0),
        ("-50", -50.0),
        ("  42  ", 42.0),
    ],
)
def test_parse_amount_valid(raw, expected):
    assert parse_amount(raw) == pytest.approx(expected)


@pytest.mark.parametrize("raw", [None, "", "   ", "abc", "1.2.3", "twelve"])
def test_parse_amount_invalid(raw):
    assert parse_amount(raw) is None
