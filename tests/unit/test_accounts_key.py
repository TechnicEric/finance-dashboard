"""routes.accounts.generate_account_key - slugify + collision-safe key generation."""

from routes.accounts import generate_account_key


def test_basic_slugify():
    assert generate_account_key("Checking Account", set()) == "checking_account"


def test_collision_appends_suffix():
    assert generate_account_key("Checking", {"checking"}) == "checking_2"


def test_collision_skips_taken_suffixes():
    assert generate_account_key("Checking", {"checking", "checking_2"}) == "checking_3"


def test_no_collision_when_key_is_free():
    assert generate_account_key("Savings", {"checking"}) == "savings"


def test_label_that_slugifies_to_empty_falls_back():
    assert generate_account_key("!!!", set()) == "account"


def test_leading_non_letter_stripped():
    assert generate_account_key("401k Plan", set()) == "k_plan"


def test_whitespace_collapsed_to_underscore():
    assert generate_account_key("My   Big Account", set()) == "my_big_account"
