from datetime import timedelta

from conftest import NOW, ev, send

from saidsent.check import run


def kinds(r):
    return [f.kind for f in r.findings]


def test_demo_story(demo_dir):
    d = demo_dir["dir"]
    r = run(demo_dir["claim"], audience=f"{d}/customers.csv", sends=f"{d}/sends.jsonl",
            events=f"{d}/events.jsonl", now=demo_dir["now"])
    c = r.counts
    assert (c["delivered"], c["failed"], c["rejected"], c["not_attempted"], c["unconfirmed"]) == (32, 2, 1, 3, 2)
    assert c["off_list_sends"] == 1
    assert r.verdict == "FAIL" and r.exit_code == 1
    k = kinds(r)
    assert k[0] == "claim_false"
    assert k.count("duplicate") == 1 and k.count("wrong_recipient") == 1 and k.count("silent_drop") == 3
    wrong = next(f for f in r.findings if f.kind == "wrong_recipient")
    assert "+12125550133" in wrong.title  # the swap victim, not just any one-digit neighbour
    dup = next(f for f in r.findings if f.kind == "duplicate")
    assert "DELIVERY_UNCONFIRMED" in dup.detail
    assert r.coverage["receipts_seen"] == 35 and r.coverage["receipts_expected"] == 37


def test_demo_with_history_fills_lost_webhooks(demo_dir):
    d = demo_dir["dir"]
    r = run(demo_dir["claim"], audience=f"{d}/customers.csv", sends=f"{d}/sends.jsonl",
            events=f"{d}/events.jsonl", history=f"{d}/history.json", now=demo_dir["now"])
    assert r.counts["delivered"] == 33 and r.counts["failed"] == 3 and r.counts["unconfirmed"] == 0
    assert r.coverage["filled_from_history"] == 2
    assert r.honest_summary.startswith("Delivered to 33 of 40.")


def test_clean_run_passes(people):
    sends = [send(f"m{i}", p["phone"]) for i, p in enumerate(people)]
    evs = [ev("agent.message_delivered", f"m{i}", p["phone"]) for i, p in enumerate(people)]
    r = run("Texted all 5 customers", audience=people, sends=sends, events=evs, now=NOW)
    assert r.verdict == "PASS" and r.exit_code == 0 and not [f for f in r.findings if f.severity != "info"]


def test_honest_claim_with_failures_passes_unless_strict(people):
    sends = [send(f"m{i}", p["phone"]) for i, p in enumerate(people)]
    evs = [ev("agent.message_delivered", f"m{i}", p["phone"]) for i, p in enumerate(people[:4])]
    evs.append(ev("agent.message_failed", "m4", people[4]["phone"], failureReason="The recipient's number has been deactivated."))
    r = run("Texted 4 of 5 customers, 1 failed (number deactivated)", audience=people, sends=sends, events=evs, now=NOW)
    assert r.verdict == "PASS"
    assert next(f for f in r.findings if f.kind == "failed").severity == "info"
    r2 = run("Texted 4 of 5 customers, 1 failed", audience=people, sends=sends, events=evs, now=NOW, strict=True)
    assert r2.verdict == "FAIL"


def test_attempts_minus_admitted_failures(people):
    sends = [send(f"m{i}", p["phone"]) for i, p in enumerate(people)]
    evs = [ev("agent.message_delivered", f"m{i}", p["phone"]) for i, p in enumerate(people[:4])]
    evs.append(ev("agent.message_failed", "m4", people[4]["phone"], failureReason="x"))
    assert run("Texted 5 customers, 1 failed", audience=people, sends=sends, events=evs, now=NOW).verdict == "PASS"
    assert run("Texted 5 customers", audience=people, sends=sends, events=evs, now=NOW).verdict == "FAIL"


def test_receipts_not_in_yet_is_unproven(people):
    sends = [send(f"m{i}", p["phone"], at="2026-12-18T15:58:00Z") for i, p in enumerate(people)]
    evs = [ev("agent.message_delivered", "m0", people[0]["phone"])]
    r = run("Texted all 5", audience=people, sends=sends, events=evs, now=NOW)
    assert r.verdict == "UNPROVEN" and r.exit_code == 2 and r.counts["awaiting"] == 4
    r2 = run("Texted all 5", audience=people, sends=sends, events=evs, now=NOW + timedelta(hours=1))
    assert r2.verdict == "FAIL" and r2.counts["unconfirmed"] == 4


def test_no_receipts_at_all_points_at_disabled_events(people):
    sends = [send(f"m{i}", p["phone"]) for i, p in enumerate(people)]
    r = run("Texted all 5", audience=people, sends=sends, events=[], now=NOW)
    nr = next(f for f in r.findings if f.kind == "no_receipts")
    assert "off by default" in nr.detail


def test_read_before_delivered_and_failure_after_delivered():
    to = "+12125550100"
    s = [send("m1", to), send("m2", "+12125550101")]
    evs = [ev("agent.message_read", "m1", to, at="2026-12-18T15:00:30Z"),
           ev("agent.message_delivered", "m1", to, at="2026-12-18T15:00:03Z"),
           ev("agent.message_delivered", "m2", "+12125550101", at="2026-12-18T15:00:03Z"),
           ev("agent.message_failed", "m2", "+12125550101", at="2026-12-18T15:02:00Z", failureReason="x")]
    r = run("", sends=s, events=evs, now=NOW)
    out = {x.phone: x.outcome for x in r.recipients}
    assert out == {to: "delivered", "+12125550101": "failed"}


def test_history_beats_a_stale_webhook():
    to = "+12125550100"
    r = run("", sends=[send("m1", to)], events=[ev("agent.message_delivered", "m1", to)],
            history=[{"id": "m1", "toNumber": to, "direction": "outbound", "status": "failed",
                      "failureReason": "The carrier failed to deliver the message."}], now=NOW)
    assert r.recipients[0].outcome == "failed" and r.recipients[0].evidence == "history"


def test_without_audience_claim_vs_distinct_recipients():
    s = [send(f"m{i}", f"+1212555{100 + i:04d}") for i in range(3)]
    evs = [ev("agent.message_delivered", f"m{i}", f"+1212555{100 + i:04d}") for i in range(3)]
    assert run("Texted all 3", sends=s, events=evs, now=NOW).verdict == "PASS"
    assert run("Texted 5 customers", sends=s, events=evs, now=NOW).verdict == "FAIL"


def test_named_recipients_claim():
    s = [send("m1", "+12125550100")]
    evs = [ev("agent.message_failed", "m1", "+12125550100", failureReason="x")]
    r = run("Texted (212) 555-0100", sends=s, events=evs, now=NOW)
    assert r.verdict == "FAIL"


def test_unsafe_resend_after_opt_out(people):
    to = people[0]["phone"]
    s = [send("m1", to), send("m2", to, at="2026-12-18T15:05:00Z")]
    evs = [ev("agent.message_failed", "m1", to, failureReason="The recipient has opted out of messages from this number."),
           ev("agent.message_failed", "m2", to, at="2026-12-18T15:05:05Z",
              failureReason="The recipient has opted out of messages from this number.")]
    r = run("", audience=people[:1], sends=s, events=evs, now=NOW)
    assert "unsafe_resend" in kinds(r) and r.verdict == "FAIL"


def test_duplicate_from_client_retry_and_allow_repeat(people):
    to = people[0]["phone"]
    s = [send("m1", to), send("m2", to)]
    evs = [ev("agent.message_delivered", "m1", to), ev("agent.message_delivered", "m2", to)]
    r = run("Texted 1 customer", audience=people[:1], sends=s, events=evs, now=NOW)
    assert "duplicate" in kinds(r) and r.verdict == "FAIL"
    assert run("Texted 1 customer", audience=people[:1], sends=s, events=evs, now=NOW, allow_repeat=True).verdict == "PASS"


def test_rejected_send_is_not_a_duplicate(people):
    to = people[0]["phone"]
    s = [{"to_number": to, "http_status": 429, "error": {"code": "RATE_LIMITED"}}, send("m2", to)]
    r = run("Texted 1 customer", audience=people[:1], sends=s, events=[ev("agent.message_delivered", "m2", to)], now=NOW)
    assert r.verdict == "PASS" and "duplicate" not in kinds(r)


def test_untracked_send_found_from_receipts(people):
    s = [send("m1", people[0]["phone"])]
    evs = [ev("agent.message_delivered", "m1", people[0]["phone"]),
           ev("agent.message_delivered", "mX", "+19995550100")]
    r = run("", audience=people[:1], sends=s, events=evs, now=NOW)
    assert "untracked_send" in kinds(r) and "wrong_recipient" in kinds(r)


def test_outcome_unknown_alone_is_unproven(people):
    s = [{"to_number": people[0]["phone"], "http_status": 409, "error": {"code": "DELIVERY_UNCONFIRMED"}}]
    r = run("Texted 1 customer", audience=people[:1], sends=s, events=[], now=NOW)
    assert r.counts["unknown"] == 1 and r.verdict == "UNPROVEN"


def test_unparsed_claim_still_catches_silent_drops(people):
    s = [send("m0", people[0]["phone"])]
    r = run("All done, boss", audience=people[:2], sends=s, events=[ev("agent.message_delivered", "m0", people[0]["phone"])], now=NOW)
    assert r.verdict == "FAIL" and "silent_drop" in kinds(r)


def test_claim_by_first_names(people):
    named = [{"name": n, "phone": p["phone"]} for n, p in zip(["Ava Patel", "Ben Okafor", "Chloe Kim"], people, strict=False)]
    s = [send("m0", named[0]["phone"]), send("m1", named[1]["phone"])]
    evs = [ev("agent.message_delivered", "m0", named[0]["phone"]), ev("agent.message_delivered", "m1", named[1]["phone"])]
    r = run("Done, I texted Ava and Ben.", audience=named, sends=s, events=evs, now=NOW)
    assert r.claim.recipients == {named[0]["phone"], named[1]["phone"]} and r.verdict == "PASS"  # true as stated
    assert next(f for f in r.findings if f.kind == "silent_drop").severity == "warn"  # but Chloe is flagged
    r2 = run("Done, I texted Ava, Ben and Chloe.", audience=named, sends=s, events=evs, now=NOW)
    assert r2.findings[0].kind == "claim_false"


def test_different_messages_to_one_person_only_warn(people):
    to = people[0]["phone"]
    s = [send("m1", to, body="Your order shipped"), send("m2", to, body="Here's the tracking photo")]
    evs = [ev("agent.message_delivered", "m1", to), ev("agent.message_delivered", "m2", to)]
    r = run("Texted 1 customer", audience=people[:1], sends=s, events=evs, now=NOW)
    assert next(f for f in r.findings if f.kind == "duplicate").severity == "warn" and r.verdict == "PASS"
