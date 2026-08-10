"""parsers.csv_parser.extract_statement_lines_csv - full-function behavior over various CSV shapes."""

import pytest

from parsers.csv_parser import extract_statement_lines_csv


def test_standard_headers():
    csv_bytes = b"Date,Description,Amount\n2024-01-15,Coffee Shop,-4.50\n2024-01-16,Paycheck,1000.00\n"
    lines = extract_statement_lines_csv(csv_bytes)
    assert len(lines) == 2
    assert lines[0]["desc"] == "Coffee Shop"
    assert lines[0]["amount"] == 4.50
    assert lines[0]["direction"] == "credit"  # negative amount -> money coming in, per this parser's convention
    assert lines[1]["direction"] == "debit"
    assert [line["id"] for line in lines] == [0, 1]


def test_separate_debit_credit_columns():
    csv_bytes = b"Date,Description,Debit,Credit\n2024-01-15,Coffee Shop,4.50,\n2024-01-16,Paycheck,,1000.00\n"
    lines = extract_statement_lines_csv(csv_bytes)
    assert len(lines) == 2
    assert lines[0]["amount"] == 4.50
    assert lines[0]["direction"] == "debit"
    assert lines[1]["amount"] == 1000.00
    assert lines[1]["direction"] == "credit"


def test_header_aliasing_is_case_insensitive():
    csv_bytes = b"Trans Date,Merchant,Amount (USD)\n2024-01-15,Coffee Shop,-4.50\n"
    lines = extract_statement_lines_csv(csv_bytes)
    assert len(lines) == 1
    assert lines[0]["desc"] == "Coffee Shop"


def test_row_with_unparseable_amount_is_silently_skipped():
    csv_bytes = b"Date,Description,Amount\n2024-01-15,Bad Row,not-a-number\n2024-01-16,Good Row,10.00\n"
    lines = extract_statement_lines_csv(csv_bytes)
    assert len(lines) == 1
    assert lines[0]["desc"] == "Good Row"


def test_no_recognizable_columns_raises():
    csv_bytes = b"Foo,Bar\n1,2\n"
    with pytest.raises(ValueError, match="Could not detect"):
        extract_statement_lines_csv(csv_bytes)


def test_undecodable_bytes_raises():
    with pytest.raises(ValueError, match="Could not read CSV"):
        extract_statement_lines_csv(b"\xff\xfe\x00\x01not valid utf-8-sig with bad continuation \xc3\x28")


def test_header_only_returns_empty_list():
    csv_bytes = b"Date,Description,Amount\n"
    assert extract_statement_lines_csv(csv_bytes) == []


def test_category_column_is_captured_lowercased():
    csv_bytes = b"Date,Description,Amount,Category\n2024-01-15,Coffee Shop,-4.50,Groceries\n"
    lines = extract_statement_lines_csv(csv_bytes)
    assert lines[0]["category_guess"] == "groceries"
