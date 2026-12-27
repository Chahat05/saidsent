import pytest

from saidsent.claims import mentions_sending, parse


@pytest.mark.parametrize("text,count,all_", [
    ("Done! Texted all 40 customers about the Friday delay.", 40, True),
    ("texted forty people", 40, False),
    ("I messaged all 12 patients to confirm tomorrow", 12, True),
    ("40 customers were texted", 40, False),
    ("Sent the reminder to everyone on the list.", None, True),
    ("Reached each of the 25 leads by SMS", 25, True),
])
def test_counts_and_scope(text, count, all_):
    c = parse(text)
    assert c.understood and c.count == count and c.scope_all == all_


def test_x_of_y_names_successes_and_admissions():
    c = parse("Messaged 33 of 40 customers. 3 failed, 2 still pending.")
    assert c.count == 33 and c.count_is_success
    assert c.admits_failures == 3 and c.admits_pending == 2


def test_explicit_numbers():
    c = parse("Texted +1 (212) 555-0101 and 212-555-0102 the address")
    assert c.recipients == {"+12125550101", "+12125550102"}


def test_json_claim():
    c = parse('{"count": 3, "recipients": ["2125550100"], "delivered": true}')
    assert c.count == 3 and c.recipients == {"+12125550100"} and c.delivered_claimed


def test_not_a_claim():
    c = parse("I refactored the webhook handler.")
    assert not c.understood
    assert not mentions_sending("I refactored the webhook handler.")


def test_delivered_wording():
    assert parse("All 40 messages were delivered").delivered_claimed
