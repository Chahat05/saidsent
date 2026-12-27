import pytest

from saidsent.taxonomy import RESEND_UNSAFE, classify


@pytest.mark.parametrize("reason,code,cat", [
    ("The recipient has opted out of messages from this number.", "", "do_not_retry"),
    ("The recipient's number is a landline or can't receive SMS.", "", "do_not_retry"),
    ("The message was filtered by the carrier.", "", "spam_blocked"),
    ("The recipient's phone is off or unreachable.", "", "retry_later"),
    ("This number reached its daily sending limit. Sending resumes tomorrow.", "", "daily_limit"),
    ("This number isn't registered for US 10DLC messaging. Register at https://agentphone.ai/register to send US SMS.", "", "fix_config"),
    ("Something brand new", "", "unknown"),
    ("", "DELIVERY_UNCONFIRMED", "outcome_unknown"),
    ("", "OUTBOUND_LIMIT_REACHED", "daily_limit"),
    ("", "30007", "spam_blocked"),
    ("", "HTTP 503", "outcome_unknown"),
    # error-handling guide: plain {"detail": ...} bodies and the third provider code
    ("", "Too many requests. Please try again in 30 seconds.", "rate_limit"),
    ("", "Insufficient balance: $0.42 available", "fix_config"),
    ("", "HTTP 402", "fix_config"),
    ("", "TELEPHONY_PROVIDER_ERROR", "outcome_unknown"),
])
def test_classify(reason, code, cat):
    assert classify(reason, code) == cat


def test_unknown_is_never_safe_to_resend():
    assert "unknown" in RESEND_UNSAFE and "outcome_unknown" in RESEND_UNSAFE


def test_plain_detail_429_is_a_refusal_not_an_unknown(tmp_path):
    from saidsent.events import load_sends
    f = tmp_path / "s.jsonl"
    f.write_text('{"to_number": "+12125550100", "http_status": 429, "detail": "Too many requests. Please try again in 30 seconds."}\n'
                 '{"to_number": "+12125550101", "http_status": 502, "error": {"code": "TELEPHONY_PROVIDER_ERROR"}}\n')
    a, b = load_sends(f)
    assert a.status == "rejected" and classify(code=a.error) == "rate_limit"
    assert b.status == "unknown" and classify(code=b.error) == "outcome_unknown"
