from conftest import ev, send

from saidsent.events import load_audience, load_events, load_history, load_sends, norm_phone


def test_norm_phone():
    assert norm_phone("(212) 555-0101") == "+12125550101"
    assert norm_phone("+1 212.555.0101") == "+12125550101"
    assert norm_phone("grp_abc") == "grp_abc"
    assert norm_phone("wa_user:US.123") == "wa_user:US.123"
    assert norm_phone(None) == ""


def test_audience_csv_dedupes(tmp_path):
    p = tmp_path / "a.csv"
    p.write_text("name,Mobile\nAva,212-555-0100\nAva again,(212) 555-0100\nBen,2125550101\n")
    a = load_audience(str(p))
    assert [r.phone for r in a] == ["+12125550100", "+12125550101"]
    assert a[0].name == "Ava"


def test_agentphone_envelope_and_webhook_retry_dedupe():
    rows = [ev("agent.message_delivered", "m1", "+12125550100", wid="w1"),
            ev("agent.message_delivered", "m1", "+12125550100", wid="w1"),
            ev("agent.message_failed", "m2", "+12125550101", wid="w2", code="30006",
               failureReason="The recipient's number is a landline or can't receive SMS.")]
    evs = load_events(rows)
    assert len(evs) == 2
    assert evs[1].state == "failed" and "landline" in evs[1].reason and evs[1].code == "30006"


def test_inbound_messages_are_not_receipts():
    rows = [{"event": "agent.message", "channel": "sms", "data": {"messageId": "x", "direction": "inbound",
                                                                  "from": "+1", "to": "+2", "message": "hi"}}]
    assert load_events(rows) == []


def test_generic_twilio_style_statuses():
    rows = [{"MessageSid": "SM1", "MessageStatus": "undelivered", "ErrorCode": "30007", "To": "+12125550100"},
            {"messageId": "SM2", "status": "carrier_filtered"}, {"messageId": "SM3", "status": "queued"}]
    evs = load_events(rows)
    assert [e.state for e in evs] == ["failed", "failed", "pending"]
    assert evs[1].reason == "carrier filtered"


def test_send_errors_split_into_rejected_and_unknown():
    rows = [send("m1", "+12125550100"),
            {"to_number": "+12125550101", "http_status": 429, "error": {"code": "CONVERSATION_STREAK_LIMIT"}},
            {"to_number": "+12125550102", "http_status": 409, "error": {"code": "DELIVERY_UNCONFIRMED"}},
            {"to_number": "+12125550103", "http_status": 503, "detail": "Service unavailable"},
            {"to_number": "+12125550104", "timeout": True},
            {"to_number": "+12125550105", "direction": "inbound"}]
    s = load_sends(rows)
    assert [x.status for x in s] == ["sent", "rejected", "unknown", "unknown", "unknown"]
    assert s[1].error == "CONVERSATION_STREAK_LIMIT"


def test_history_file_shapes(tmp_path):
    p = tmp_path / "h.json"
    p.write_text('{\n "data": [\n  {"id": "m1", "toNumber": "+12125550100", "direction": "outbound", "status": "delivered"},\n'
                 '  {"id": "m0", "direction": "inbound", "status": "received"}\n ]\n}\n')
    h = load_history(str(p))
    assert len(h) == 1 and h[0].source == "history" and h[0].state == "delivered"


def test_bad_jsonl_line_reports_location(tmp_path):
    p = tmp_path / "e.jsonl"
    p.write_text('{"messageId": "a", "status": "sent"}\nnot json\n')
    import pytest
    with pytest.raises(ValueError, match="e.jsonl:2"):
        load_events(str(p))


def test_group_and_other_ids_are_not_mangled():
    from saidsent.events import is_phone, norm_phone
    # AgentPhone: preserve groupId exactly, don't assume every transport uses a grp_ prefix
    assert norm_phone("grp_abc123") == "grp_abc123"
    assert norm_phone("chat8812345") == "chat8812345"
    assert norm_phone("wa_user:US.1234567890123456") == "wa_user:US.1234567890123456"
    assert norm_phone("(212) 555-0100") == "+12125550100"
    assert norm_phone("+44 20 7946 0958") == "+442079460958"
    assert is_phone("+12125550100") and not is_phone("chat8812345")


def test_group_without_prefix_is_never_flagged_off_list():
    from saidsent.claims import parse as parse_claim
    from saidsent.events import load_audience, load_events, load_sends
    from saidsent.reconcile import reconcile
    aud = load_audience([{"phone": "+12125550100", "name": "Ava Patel"}])
    sends = load_sends([{"id": "m1", "status": "sent", "to_number": "+12125550100"},
                        {"id": "m2", "status": "sent", "to_number": "chat8812345"}])
    evs = load_events([{"messageId": "m1", "status": "delivered"}, {"messageId": "m2", "status": "delivered"}])
    res = reconcile(aud, sends, evs, parse_claim("Texted Ava"))
    assert not [f for f in res.findings if f.kind == "wrong_recipient"]
