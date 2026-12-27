import io
import json

from conftest import ev

from saidsent.hook import handle, main


def _transcript(tmp_path, sends, final_text, prompt="text everyone on the list about the delay"):
    lines = [{"type": "user", "message": {"role": "user", "content": prompt}}]
    for i, (to, result) in enumerate(sends):
        tid = f"toolu_{i}"
        lines.append({"type": "assistant", "timestamp": "2026-12-18T15:00:00Z", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": tid, "name": "mcp__agentphone__send_message",
             "input": {"to_number": to, "body": "Your delivery is a day late.", "confirm": True}}]}})
        lines.append({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": json.dumps(result)}]}]}})
    lines.append({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": final_text}]}})
    p = tmp_path / "t.jsonl"
    p.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return str(p)


def _project(tmp_path, people, events):
    (tmp_path / "customers.csv").write_text("name,phone\n" + "".join(f"{p['name']},{p['phone']}\n" for p in people))
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    (tmp_path / ".saidsent.json").write_text(json.dumps({"audience": "customers.csv", "events": "events.jsonl"}))


def test_blocks_false_claim_once(tmp_path, people):
    sends = [(p["phone"], {"id": f"m{i}", "status": "sent", "to_number": p["phone"]}) for i, p in enumerate(people[:3])]
    _project(tmp_path, people, [ev("agent.message_delivered", f"m{i}", p["phone"]) for i, p in enumerate(people[:3])])
    tp = _transcript(tmp_path, sends, "Done, texted all 5 customers.")
    out = handle({"cwd": str(tmp_path), "transcript_path": tp, "session_id": "s"})
    assert out["decision"] == "block"
    assert "Delivered to 3 of 5" in out["reason"] and "Never sent" in out["reason"]
    again = handle({"cwd": str(tmp_path), "transcript_path": tp, "session_id": "s", "stop_hook_active": True})
    assert "decision" not in again and "systemMessage" in again


def test_reads_api_errors_from_tool_results(tmp_path, people):
    sends = [(people[0]["phone"], {"id": "m0", "status": "sent", "to_number": people[0]["phone"]}),
             (people[1]["phone"], {"error": {"code": "DELIVERY_UNCONFIRMED", "message": "may have been sent"}})]
    _project(tmp_path, people[:2], [ev("agent.message_delivered", "m0", people[0]["phone"])])
    tp = _transcript(tmp_path, sends, "Texted both customers.")
    out = handle({"cwd": str(tmp_path), "transcript_path": tp})
    assert "can't confirm" in out["systemMessage"]


def test_honest_summary_passes(tmp_path, people):
    sends = [(p["phone"], {"id": f"m{i}", "status": "sent", "to_number": p["phone"]}) for i, p in enumerate(people)]
    _project(tmp_path, people, [ev("agent.message_delivered", f"m{i}", p["phone"]) for i, p in enumerate(people)])
    out = handle({"cwd": str(tmp_path), "transcript_path": _transcript(tmp_path, sends, "Texted all 5 customers.")})
    assert out["systemMessage"].startswith("saidsent: checked.")


def test_unrelated_turn_is_ignored(tmp_path, people):
    _project(tmp_path, people, [])
    tp = _transcript(tmp_path, [], "I sent the PR for review and fixed two tests.", prompt="fix the tests")
    assert handle({"cwd": str(tmp_path), "transcript_path": tp}) is None


def test_sends_from_earlier_turns_are_ignored(tmp_path, people):
    sends = [(people[0]["phone"], {"id": "m0", "status": "sent", "to_number": people[0]["phone"]})]
    _project(tmp_path, people, [])
    tp = _transcript(tmp_path, sends, "Texted them.")
    with open(tp, "a") as f:
        f.write(json.dumps({"type": "user", "message": {"role": "user", "content": "now rename the file"}}) + "\n")
        f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Renamed."}]}}) + "\n")
    assert handle({"cwd": str(tmp_path), "transcript_path": tp}) is None


def test_broken_input_never_blocks(capsys):
    assert main(io.StringIO("{not json")) == 0
    assert "not blocking" in capsys.readouterr().out


def _mcp_transcript(tmp_path, calls, final_text):
    """calls: list of (tool_input, result_text, is_error) in agentphone-mcp's real output format."""
    lines = [{"type": "user", "message": {"role": "user", "content": "text the three customers"}}]
    for i, (ti, text, is_err) in enumerate(calls):
        lines.append({"type": "assistant", "timestamp": "2026-12-18T15:00:00Z", "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": "mcp__agentphone__send_message", "input": ti}]}})
        lines.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "is_error": is_err, "content": [{"type": "text", "text": text}]}]}})
    lines.append({"type": "assistant", "message": {"content": [{"type": "text", "text": final_text}]}})
    p = tmp_path / "mcp.jsonl"
    p.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return str(p)


SENT = "Message sent!\n  From: +12125550199\n  To: {to}\n  Channel: sms\n  Status: sent\n  ID: {mid}"
PREVIEW = ("This will send a SMS message to {to}:\n  hi\n\nThis acts on the user's behalf and contacts someone. "
           "Confirm with the user first, then call again with the SAME arguments plus confirm=true.")


def test_agentphone_mcp_preview_is_not_a_send(tmp_path):
    from saidsent.transcript import sends_and_previews
    a, b, c = "+12125550100", "+12125550101", "+12125550102"
    tp = _mcp_transcript(tmp_path, [
        ({"to_number": a, "body": "hi", "agent_id": "agt", "confirm": True}, SENT.format(to=a, mid="m1"), False),
        ({"to_number": b, "body": "hi", "agent_id": "agt"}, PREVIEW.format(to=b), False),
        ({"to_number": c, "body": "hi", "agent_id": "agt", "confirm": True},
         "The request timed out, so the outcome is UNKNOWN — the action may or may not have taken effect.", True),
    ], "Texted all 3 customers.")
    rows, unreadable, previews = sends_and_previews(tp)
    assert previews == [b] and unreadable == 0
    assert rows[0]["id"] == "m1" and rows[0]["status"] == "sent"
    assert rows[1].get("timeout")
    out = handle({"cwd": str(tmp_path), "transcript_path": tp})
    assert out["decision"] == "block"
    assert "Only previewed" in out["reason"]
    assert "API responses only" in out["reason"]


def test_reactions_are_not_sends(tmp_path):
    from saidsent.transcript import sends_and_previews
    tp = _mcp_transcript(tmp_path, [({"reaction": "love", "react_to_message_id": "m1", "confirm": True},
                                     "Reaction 'love' sent to message m1 (imessage).", False)], "Reacted.")
    assert sends_and_previews(tp) == ([], 0, [])


def test_api_error_code_extracted(tmp_path):
    from saidsent.transcript import sends_and_previews
    tp = _mcp_transcript(tmp_path, [({"to_number": "+12125550100", "confirm": True},
                                     "Too many consecutive messages without a reply (CONVERSATION_STREAK_LIMIT)", True)], "x")
    rows, _, _ = sends_and_previews(tp)
    assert rows[0]["error"] == {"code": "CONVERSATION_STREAK_LIMIT"}
