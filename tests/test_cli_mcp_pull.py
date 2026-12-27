import json

import pytest

from saidsent.cli import main


def test_demo_exit_codes(capsys):
    assert main(["demo", "--no-color"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL") and "Delivered to 32 of 40" in out


def test_check_json_and_markdown(demo_dir, tmp_path, capsys, monkeypatch):
    d = demo_dir["dir"]
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    code = main(["check", "--claim", f"@{d}/claim.txt", "--audience", f"{d}/customers.csv", "--sends", f"{d}/sends.jsonl",
                 "--events", f"{d}/events.jsonl", "--history", f"{d}/history.json", "--now", demo_dir["now"],
                 "--format", "json", "--out", str(tmp_path / "r.md")])
    assert code == 1
    j = json.loads(capsys.readouterr().out)
    assert j["verdict"] == "FAIL" and j["counts"]["delivered"] == 33
    assert "saidsent: FAIL" in summary.read_text() and "| outcome | count |" in (tmp_path / "r.md").read_text()


def test_usage_errors(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["check", "--claim", "x"]) == 64
    assert main(["check", "--claim", "x", "--sends", "nope.jsonl"]) == 64
    assert "no such file" in capsys.readouterr().err


def test_mcp_tools_direct(demo_dir, monkeypatch, tmp_path):
    from saidsent import mcp_server
    d = demo_dir["dir"]
    (tmp_path / ".saidsent.json").write_text(json.dumps({"audience": f"{d}/customers.csv", "sends": f"{d}/sends.jsonl",
                                                          "events": f"{d}/events.jsonl", "history": f"{d}/history.json"}))
    monkeypatch.setenv("SAIDSENT_ROOT", str(tmp_path))
    v = mcp_server.verify_sends("Texted all 40 customers")
    assert v["verdict"] == "FAIL" and v["honest_summary"].startswith("Delivered to 33 of 40")
    one = mcp_server.recipient_status("212-555-0105")
    assert one["found"] and one["attempts"] == 2 and any(f["kind"] == "duplicate" for f in one["findings"])
    assert mcp_server.parse_claim("texted 12 patients")["count"] == 12


def test_mcp_server_registers_tools():
    pytest.importorskip("mcp")
    import asyncio
    from saidsent.mcp_server import build_server
    s = build_server()
    names = {t.name for t in asyncio.run(s.list_tools())}
    assert names == {"verify_sends", "recipient_status", "parse_claim"}


def test_pull_paginates_and_keeps_outbound():
    from saidsent.pull import pull
    pages = {
        "/v1/conversations?limit=100&offset=0": {"data": [{"id": "c1", "lastMessageAt": "2026-12-18T15:10:00Z"},
                                                          {"id": "c2", "lastMessageAt": "2026-12-01T00:00:00Z"}],
                                                 "hasMore": True},
        "/v1/conversations?limit=100&offset=2": {"data": [{"id": "c3", "lastMessageAt": "2026-12-18T15:20:00Z"}], "hasMore": False},
    }
    msgs = {
        "c1": [{"data": [{"id": "m1", "direction": "outbound", "status": "delivered", "receivedAt": "2026-12-18T15:01:00Z"},
                         {"id": "i1", "direction": "inbound", "receivedAt": "2026-12-18T15:02:00Z"}], "hasMore": True},
               {"data": [{"id": "m2", "direction": "outbound", "status": "failed", "receivedAt": "2026-12-18T15:03:00Z"}], "hasMore": False}],
        "c3": [{"data": [{"id": "m3", "direction": "outbound", "status": "sent", "receivedAt": "2026-12-18T15:05:00Z"}], "hasMore": False}],
    }
    calls = []

    def fetch(path):
        calls.append(path)
        if path.startswith("/v1/conversations?"):
            return pages[path]
        cid = path.split("/")[3]
        return msgs[cid].pop(0)

    out = pull(fetch, "2026-12-18T15:00:00Z")
    assert [m["id"] for m in out] == ["m1", "m2", "m3"]
    assert not any("/c2/" in c for c in calls)  # stale thread skipped


def test_redact(capsys):
    assert main(["demo", "--no-color", "--brief"]) == 1
    from saidsent.report import redact
    assert redact("call +12125550105 now") == "call +*******0105 now"


def test_wait_returns_once_receipts_land(tmp_path, capsys):
    import threading, time as _t
    from conftest import ev, send
    s = tmp_path / "s.jsonl"; e = tmp_path / "e.jsonl"
    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    s.write_text(json.dumps(send("m1", "+12125550100", at=now)) + "\n")
    e.write_text("")

    def land():
        _t.sleep(0.5)
        e.write_text(json.dumps(ev("agent.message_delivered", "m1", "+12125550100", at=now)) + "\n")
    threading.Thread(target=land).start()
    t0 = _t.monotonic()
    code = main(["check", "--claim", "texted 1 customer", "--sends", str(s), "--events", str(e), "--wait", "20", "--no-color"])
    assert code == 0 and _t.monotonic() - t0 < 15


def test_mcp_over_stdio(demo_dir, tmp_path):
    pytest.importorskip("mcp")
    import asyncio, os, sys
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    d = demo_dir["dir"]
    (tmp_path / ".saidsent.json").write_text(json.dumps({"audience": f"{d}/customers.csv", "sends": f"{d}/sends.jsonl",
                                                          "events": f"{d}/events.jsonl"}))
    src = os.path.join(os.path.dirname(__file__), "..", "src")
    params = StdioServerParameters(command=sys.executable, args=["-m", "saidsent.mcp_server"],
                                   env={**os.environ, "SAIDSENT_ROOT": str(tmp_path), "PYTHONPATH": src})

    async def go():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool("verify_sends", {"summary": "Texted all 40 customers"})
                return json.loads(res.content[0].text)
    out = asyncio.run(go())
    assert out["verdict"] in ("FAIL", "UNPROVEN") and out["counts"]["delivered"] == 32


def test_hook_example_replays(tmp_path):
    import os, shutil, subprocess, sys
    ex = os.path.join(os.path.dirname(__file__), "..", "examples", "claude-code-hook")
    dst = tmp_path / "ex"
    shutil.copytree(ex, dst)
    payload = json.dumps({"transcript_path": str(dst / "transcript.jsonl"), "cwd": str(dst), "stop_hook_active": False})
    src = os.path.join(os.path.dirname(__file__), "..", "src")
    p = subprocess.run([sys.executable, "-m", "saidsent", "hook", "stop"], input=payload, capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": src})
    out = json.loads(p.stdout)
    assert p.returncode == 0 and out["decision"] == "block" and "Only previewed" in out["reason"]


def test_pull_pages_newest_first_without_losing_messages():
    """The docs don't state page order. If pages come newest first, walk back with `before`."""
    import urllib.parse
    from saidsent.pull import pull
    allm = [{"id": f"m{i}", "direction": "outbound", "status": "delivered",
             "receivedAt": f"2026-12-18T15:{i:02d}:00Z"} for i in range(1, 6)]

    def fetch(path):
        if path.startswith("/v1/conversations?"):
            return {"data": [{"id": "c1", "lastMessageAt": "2026-12-18T15:05:00Z"}], "hasMore": False}
        q = dict(urllib.parse.parse_qsl(path.split("?", 1)[1]))
        rows = [m for m in allm if m["receivedAt"] > q["after"] and ("before" not in q or m["receivedAt"] < q["before"])]
        rows = sorted(rows, key=lambda m: m["receivedAt"], reverse=True)
        return {"data": rows[:2], "hasMore": len(rows) > 2}

    out = pull(fetch, "2026-12-18T15:00:00Z")
    assert sorted(m["id"] for m in out) == ["m1", "m2", "m3", "m4", "m5"]
