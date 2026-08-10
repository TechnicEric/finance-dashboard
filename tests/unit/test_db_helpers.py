"""db.month_end_date / db.has_data - pure helpers used across dashboard/entry routes."""

from datetime import datetime

import pytest

from db import has_data, month_end_date


@pytest.mark.parametrize(
    ("dt", "expected"),
    [
        (datetime(2024, 2, 1), "2024-02-29"),  # leap year
        (datetime(2023, 2, 1), "2023-02-28"),  # non-leap year
        (datetime(2024, 4, 15), "2024-04-30"),  # 30-day month
        (datetime(2024, 1, 1), "2024-01-31"),  # 31-day month
    ],
)
def test_month_end_date(dt, expected):
    assert month_end_date(dt) == expected


def test_has_data_false_when_only_excluded_keys_set():
    row = {"id": 1, "date": "2024-01-31", "career_label": "engineer"}
    assert has_data(row) is False


def test_has_data_true_for_explicit_zero():
    """A 0.0 balance is recorded data, distinct from a column that's never been touched (None)."""
    row = {"id": 1, "date": "2024-01-31", "career_label": None, "checking": 0.0}
    assert has_data(row) is True


def test_has_data_false_for_none_column():
    row = {"id": 1, "date": "2024-01-31", "career_label": None, "checking": None}
    assert has_data(row) is False


def test_has_data_true_for_nonzero_column():
    row = {"id": 1, "date": "2024-01-31", "checking": 500.0}
    assert has_data(row) is True
