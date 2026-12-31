"""Batch send responses, national number formats, and client references."""
import json

import pytest
from conftest import NOW, T0, ev, send

from saidsent.check import run
from saidsent.cli import main
from saidsent.events import load_audience, load_events, load_sends, norm_phone


def forty():
    return [{"name": f"C{i}", "phone": f"+1212555{200 + i:04d}"} for i in range(40)]


def batch_40(people):
    entries = []
    for i, p in enumerate(people):
        if i < 2:
            entries.append({"to": p["phone"], "id": f"m{i}", "status": "queued"})
        else:
            entries.append({"to": p["phone"], "status": "failed",
                            "error": {"code": "INVALID_NUMBER", "message": "not a mobile number"}})
    return {"id": "batch_1", "status": "sent", "sent_at": T0, "body": "Your order is ready", "results": entries}


# 1. batch responses

def test_batch_is_split_per_recipient_and_top_status_ignored():
    people = forty()
    sends = load_sends([batch_40(people)])
    assert len(sends) == 40
    assert [s.status for s in sends[:2]] == ["pending", "pending"]
    assert all(s.status == "rejected" for s in sends[2:])
    assert sends[2].error == "INVALID_NUMBER"
    assert sends[0].body == "Your order is ready" and sends[0].sent_at is not None


def test_batch_with_38_failures_fails_the_claim():
    people = forty()
    evs = [ev("agent.message_delivered", f"m{i}", people[i]["phone"]) for i in range(2)]
    r = run("Texted all 40 customers", audience=people, sends=[batch_40(people)], events=evs, now=NOW)
    assert r.verdict == "FAIL"
    assert r.counts["delivered"] <= 2
    assert r.counts["delivered"] == 2 and r.counts["rejected"] == 38
    assert r.findings[0].kind == "claim_false"


def test_batch_as_one_json_document_on_disk(tmp_path):
    people = forty()
    p = tmp_path / "sends.json"
    p.write_text(json.dumps(batch_40(people)))
    r = run("Texted all 40 customers", audience=people, sends=str(p), events=[], now=NOW)
    assert r.verdict == "FAIL" and r.counts["rejected"] == 38 and r.counts["delivered"] == 0


def test_batch_entry_without_status_or_id_is_unknown_not_sent():
    sends = load_sends([{"status": "accepted", "messages": [
        {"to": "+12125550100", "messageId": "m1"},
        {"to": "+12125550101"}]}])
    assert [s.status for s in sends] == ["sent", "unknown"]
    bare = load_sends([{"status": "sent", "recipients": ["+12125550102"]}])
    assert bare[0].status == "unknown"


def test_single_send_with_data_dict_is_not_a_batch():
    s = load_sends([{"id": "m1", "status": "sent", "to_number": "+12125550100", "data": [{"x": 1}]}])
    assert len(s) == 1 and s[0].message_id == "m1"


# 2. number formats

def test_indian_numbers_match_with_default_country():
    forms = ["+91 99490 15486", "919949015486", "09949015486", "0 99490 15486", "9949015486"]
    assert {norm_phone(f, "IN") for f in forms} == {"+919949015486"}
    assert norm_phone("+91 99490 15486") == "+919949015486"


def test_us_numbers_still_work():
    assert norm_phone("(212) 555-0100") == "+12125550100"
    assert norm_phone("(212) 555-0100", "US") == "+12125550100"
    assert norm_phone("12125550100", "US") == "+12125550100"
    assert norm_phone("011 44 20 7946 0958", "US") == "+442079460958"


def test_uk_trunk_zero_and_international_prefix():
    assert norm_phone("07700 900123", "GB") == "+447700900123"
    assert norm_phone("0044 7700 900123") == "+447700900123"
    assert norm_phone("+44 7700 900123", "IN") == "+447700900123"


def test_trunk_zero_without_country_is_kept_as_written():
    assert norm_phone("09949015486") == "09949015486"
    assert norm_phone("0 99490 15486") == "0 99490 15486"
    assert not norm_phone("09949015486").startswith("+0")


def test_unknown_country_is_a_clear_error():
    with pytest.raises(ValueError, match="unknown default country"):
        norm_phone("09949015486", "XX")
    assert norm_phone("09949015486", "+91") == "+919949015486"


def test_default_country_end_to_end(tmp_path, write_jsonl):
    aud = tmp_path / "a.csv"
    aud.write_text("name,phone\nAsha,09949015486\n")
    sends = write_jsonl("s.jsonl", [send("m1", "+91 99490 15486")])
    evs = write_jsonl("e.jsonl", [ev("agent.message_delivered", "m1", "919949015486")])
    r = run("Texted Asha", audience=str(aud), sends=sends, events=evs, now=NOW, default_country="IN")
    assert r.verdict == "PASS" and r.counts["delivered"] == 1 and r.counts["off_list_sends"] == 0
    loose = run("Texted Asha", audience=str(aud), sends=sends, events=evs, now=NOW)
    assert loose.verdict == "FAIL"
    assert any(f.kind == "unnormalised_number" and "--default-country" in f.action for f in loose.findings)
    assert load_audience(str(aud), "IN")[0].extra["phone"] == "09949015486"  # raw kept for display


def test_cli_default_country_flag(tmp_path, write_jsonl, capsys):
    aud = tmp_path / "a.csv"
    aud.write_text("name,phone\nAsha,09949015486\n")
    sends = write_jsonl("s.jsonl", [send("m1", "+919949015486")])
    evs = write_jsonl("e.jsonl", [ev("agent.message_delivered", "m1", "+919949015486")])
    args = ["check", "--claim", "Texted Asha", "--audience", str(aud), "--sends", sends, "--events", evs,
            "--now", NOW.isoformat(), "--no-color"]
    assert main(args + ["--default-country", "IN"]) == 0
    assert main(args + ["--default-country", "ZZ"]) == 64
    capsys.readouterr()


def test_mcp_tool_takes_default_country(tmp_path, write_jsonl):
    from saidsent.mcp_server import recipient_status, verify_sends
    aud = tmp_path / "a.csv"
    aud.write_text("name,phone\nAsha,09949015486\n")
    sends = write_jsonl("s.jsonl", [send("m1", "+919949015486")])
    evs = write_jsonl("e.jsonl", [ev("agent.message_delivered", "m1", "+919949015486")])
    out = verify_sends("Texted Asha", str(aud), sends, evs, default_country="IN")
    assert out["verdict"] == "PASS"
    st = recipient_status("0 99490 15486", str(aud), sends, evs, default_country="IN")
    assert st["found"] and st["outcome"] == "delivered"


# 3. client references

def test_reference_ties_receipt_to_send_that_timed_out(people):
    p = people[0]["phone"]
    sends = [{"to_number": p, "timeout": True, "sent_at": T0, "clientReference": "order-17"}]
    evs = [ev("agent.message_delivered", "prov_9", p, metadata={"client_reference": "order-17"})]
    loaded = load_events(evs)
    assert loaded[0].client_ref == "order-17"
    r = run(f"Texted {p}", audience=people[:1], sends=sends, events=evs, now=NOW)
    assert r.verdict == "PASS" and r.counts["delivered"] == 1
    assert r.recipients[0].message_ids == ["prov_9"]
    assert not [f for f in r.findings if f.kind in ("untracked_send", "duplicate")]


def test_reference_keys_in_metadata_and_snake_case():
    s = load_sends([{"to": "+12125550100", "timeout": True, "metadata": {"ref": "a1"}},
                    {"to": "+12125550101", "timeout": True, "client_ref": "a2"}])
    assert [x.client_ref for x in s] == ["a1", "a2"]
    e = load_events([{"messageId": "", "status": "delivered", "client_reference": "a3"}])
    assert e[0].client_ref == "a3"


def test_receipt_with_only_a_reference_reaches_its_send(people):
    p = people[0]["phone"]
    sends = [send("m1", p, clientReference="r-1")]
    evs = [{"status": "delivered", "clientReference": "r-1", "timestamp": T0}]
    r = run(f"Texted {p}", audience=people[:1], sends=sends, events=evs, now=NOW)
    assert r.counts["delivered"] == 1 and r.verdict == "PASS"


def test_never_matches_on_phone_and_time(people):
    p = people[0]["phone"]
    sends = [{"to_number": p, "timeout": True, "sent_at": T0}]
    evs = [ev("agent.message_delivered", "prov_9", p, at=T0)]
    r = run("", audience=people[:1], sends=sends, events=evs, now=NOW)
    timed_out = next(s for s in load_sends(sends))
    assert timed_out.message_id == ""
    assert any(f.kind == "untracked_send" for f in r.findings)
    assert "prov_9" in r.recipients[0].message_ids


def test_resend_after_unknown_without_same_reference_gets_advice(people):
    p = people[0]["phone"]
    sends = [{"to_number": p, "http_status": 409, "error": {"code": "DELIVERY_UNCONFIRMED"}, "sent_at": T0,
              "body": "hi", "clientReference": "r-1"},
             send("m2", p, clientReference="r-2")]
    evs = [ev("agent.message_delivered", "m2", p)]
    r = run(f"Texted {p}", audience=people[:1], sends=sends, events=evs, now=NOW)
    dup = next(f for f in r.findings if f.kind == "duplicate")
    assert "Check message history before resending" in dup.action and "same client reference" in dup.action
    assert r.verdict == "FAIL"


def test_resend_reusing_the_reference_is_not_a_duplicate(people):
    p = people[0]["phone"]
    sends = [{"to_number": p, "timeout": True, "sent_at": T0, "body": "hi", "clientReference": "r-1"},
             send("m2", p, clientReference="r-1")]
    evs = [ev("agent.message_delivered", "m2", p, clientReference="r-1")]
    r = run(f"Texted {p}", audience=people[:1], sends=sends, events=evs, now=NOW)
    assert not [f for f in r.findings if f.kind in ("duplicate", "untracked_send")]
    assert r.verdict == "PASS" and r.counts["delivered"] == 1
