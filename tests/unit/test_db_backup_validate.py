"""db_backup.validate_payload - one test per independent validation branch."""

import copy

import pytest

from db_backup import validate_payload

VALID_PAYLOAD = {
    "accounts": [
        {
            "key": "checking",
            "label": "Checking",
            "is_active": True,
            "sort_order": 0,
            "color": "#fff",
            "account_type": "asset",
        },
    ],
    "monthly_snapshots": [
        {"date": "2024-01-31", "net_worth": 100.0, "checking": 100.0},
    ],
    "import_snapshots": [
        {"month_date": "2024-01-31", "imported_at": "2024-01-31T00:00:00", "filename": "jan.csv", "lines": []},
    ],
    "account_transactions": [
        {
            "account_key": "checking",
            "month_date": "2024-01-31",
            "txn_date": "2024-01-15",
            "amount": 100.0,
            "type": "delta",
            "source": "import",
            "import_snapshot_index": 0,
        },
    ],
}


def _mutated(**overrides):
    """Deep-copy VALID_PAYLOAD and apply top-level field overrides."""
    payload = copy.deepcopy(VALID_PAYLOAD)
    payload.update(overrides)
    return payload


def test_valid_payload_passes():
    assert validate_payload(copy.deepcopy(VALID_PAYLOAD)) is None


def test_non_dict_payload():
    assert validate_payload(["not", "a", "dict"]) is not None


@pytest.mark.parametrize("field", ["accounts", "monthly_snapshots", "import_snapshots", "account_transactions"])
def test_missing_required_field(field):
    payload = copy.deepcopy(VALID_PAYLOAD)
    del payload[field]
    assert validate_payload(payload) is not None


@pytest.mark.parametrize("field", ["accounts", "monthly_snapshots", "import_snapshots", "account_transactions"])
def test_required_field_wrong_type(field):
    assert validate_payload(_mutated(**{field: "not a list"})) is not None


def test_account_not_a_dict():
    assert validate_payload(_mutated(accounts=["nope"])) is not None


@pytest.mark.parametrize("bad_key", ["Checking", "1abc", "has space", ""])
def test_account_invalid_key_format(bad_key):
    payload = _mutated()
    payload["accounts"][0]["key"] = bad_key
    payload["account_transactions"] = []  # avoid unrelated "unknown key" error masking this one
    assert validate_payload(payload) is not None


def test_account_duplicate_key():
    payload = _mutated()
    payload["accounts"].append(dict(payload["accounts"][0]))
    assert validate_payload(payload) is not None


def test_account_missing_label():
    payload = _mutated()
    payload["accounts"][0]["label"] = ""
    assert validate_payload(payload) is not None


def test_account_invalid_account_type():
    payload = _mutated()
    payload["accounts"][0]["account_type"] = "not_a_real_type"
    assert validate_payload(payload) is not None


def test_snapshot_not_a_dict():
    assert validate_payload(_mutated(monthly_snapshots=["nope"])) is not None


def test_snapshot_missing_date():
    payload = _mutated()
    del payload["monthly_snapshots"][0]["date"]
    assert validate_payload(payload) is not None


def test_snapshot_invalid_column_name():
    payload = _mutated()
    payload["monthly_snapshots"][0]["Bad Column"] = 1.0
    assert validate_payload(payload) is not None


def test_import_snapshot_not_a_dict():
    assert validate_payload(_mutated(import_snapshots=["nope"])) is not None


def test_import_snapshot_missing_month_date():
    payload = _mutated()
    del payload["import_snapshots"][0]["month_date"]
    assert validate_payload(payload) is not None


def test_import_snapshot_missing_imported_at():
    payload = _mutated()
    del payload["import_snapshots"][0]["imported_at"]
    assert validate_payload(payload) is not None


def test_import_snapshot_lines_not_a_list():
    payload = _mutated()
    payload["import_snapshots"][0]["lines"] = "not a list"
    assert validate_payload(payload) is not None


def test_transaction_not_a_dict():
    assert validate_payload(_mutated(account_transactions=["nope"])) is not None


def test_transaction_unknown_account_key():
    payload = _mutated()
    payload["account_transactions"][0]["account_key"] = "does_not_exist"
    assert validate_payload(payload) is not None


def test_transaction_missing_month_date():
    payload = _mutated()
    del payload["account_transactions"][0]["month_date"]
    assert validate_payload(payload) is not None


def test_transaction_missing_txn_date():
    payload = _mutated()
    del payload["account_transactions"][0]["txn_date"]
    assert validate_payload(payload) is not None


def test_transaction_non_numeric_amount():
    payload = _mutated()
    payload["account_transactions"][0]["amount"] = "100"
    assert validate_payload(payload) is not None


def test_transaction_invalid_type():
    payload = _mutated()
    payload["account_transactions"][0]["type"] = "not_a_type"
    assert validate_payload(payload) is not None


def test_transaction_invalid_source():
    payload = _mutated()
    payload["account_transactions"][0]["source"] = "not_a_source"
    assert validate_payload(payload) is not None


def test_transaction_import_source_non_int_index():
    payload = _mutated()
    payload["account_transactions"][0]["import_snapshot_index"] = "0"
    assert validate_payload(payload) is not None


def test_transaction_import_source_out_of_range_index():
    payload = _mutated()
    payload["account_transactions"][0]["import_snapshot_index"] = 5
    assert validate_payload(payload) is not None


@pytest.mark.parametrize("bool_idx", [True, False])
def test_transaction_import_source_bool_index_rejected(bool_idx):
    """bool is an int subclass in Python - True/False must not slip past `isinstance(idx, int)`."""
    payload = _mutated()
    payload["account_transactions"][0]["import_snapshot_index"] = bool_idx
    assert validate_payload(payload) is not None


def test_transaction_manual_source_must_not_set_index():
    payload = _mutated()
    payload["account_transactions"][0]["source"] = "manual"
    payload["account_transactions"][0]["import_snapshot_index"] = 0
    assert validate_payload(payload) is not None


def test_transaction_manual_source_with_none_index_is_valid():
    payload = _mutated()
    payload["account_transactions"][0]["source"] = "manual"
    payload["account_transactions"][0]["import_snapshot_index"] = None
    assert validate_payload(payload) is None
