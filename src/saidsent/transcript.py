"""Pull the agent's sends straight out of a Claude Code transcript.

When the agent texts through an MCP server (AgentPhone's, or any tool whose name looks like
send_message / send_sms), every call and its result are already in the session transcript. This
reads them so the Stop hook needs no extra logging: tool input gives the intended recipient, the
tool result gives the message id and status, or the error the API returned.

This is heuristic by design: it only trusts tool results that parse as JSON (or contain one), and
it reports how many send-like calls it could not read instead of guessing.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SEND_TOOL = re.compile(r"(send[_-]?(message|sms|text|imessage)|messages?[_-]send|text[_-]contact)", re.I)


def _json_in(text: str):
    text = (text or "").strip()
    for cand in (text, text[text.find("{"): text.rfind("}") + 1] if "{" in text else ""):
        if not cand:
            continue
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            continue
    return None


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
    return ""


SENT_TEXT = {k: re.compile(rf"^\s*{k}:\s*(.+?)\s*$", re.M | re.I) for k in ("To", "Status", "ID", "Channel", "From")}
CODE_RE = re.compile(r"\b([A-Z][A-Z_]{5,}[A-Z])\b")


def _parse_sent_text(text: str) -> dict | None:
    """agentphone-mcp's send_message success text: 'Message sent!\n  To: ...\n  Status: ...\n  ID: ...'."""
    if "message sent" not in text.lower():
        return None
    got = {k: (m.group(1) if (m := rx.search(text)) else None) for k, rx in SENT_TEXT.items()}
    if not got["To"]:
        return None
    return {"to_number": got["To"], "status": (got["Status"] or "sent").lower(), "id": got["ID"],
            "channel": got["Channel"], "from_number": got["From"]}


def sends_from_transcript(path: str | Path, this_turn: bool = True) -> tuple[list[dict], int]:
    rows, unreadable, _previews = sends_and_previews(path, this_turn)
    return rows, unreadable


def sends_and_previews(path: str | Path, this_turn: bool = True) -> tuple[list[dict], int, list[str]]:
    """Returns (send rows shaped like POST /v1/messages responses, count of unreadable send calls,
    recipients that were only previewed).

    agentphone-mcp's send_message returns a preview and sends nothing unless confirm=true, so a
    call without it is recorded as a preview, never as a send.
    """
    calls: dict[str, dict] = {}
    rows, unreadable, previews = [], 0, []
    entries = []
    for line in Path(path).read_text(errors="replace").splitlines():
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if this_turn:  # only the sends since the user's last real prompt
        start = 0
        for i, e in enumerate(entries):
            c = (e.get("message") or {}).get("content")
            if e.get("type") == "user" and not (isinstance(c, list) and any(
                    isinstance(b, dict) and b.get("type") == "tool_result" for b in c)):
                start = i
        entries = entries[start:]
    for e in entries:
        content = (e.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and SEND_TOOL.search(str(b.get("name", ""))):
                ti = b.get("input") or {}
                if ti.get("reaction") or ti.get("react_to_message_id"):
                    continue  # a tapback, not a message
                calls[b.get("id")] = {"input": ti, "at": e.get("timestamp"), "name": str(b.get("name", ""))}
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                call = calls.pop(b["tool_use_id"])
                ti = call["input"]
                to = ti.get("to_number") or ti.get("to") or ti.get("phone") or ti.get("recipient")
                text = _result_text(b.get("content"))
                res = _json_in(text)
                structured = e.get("toolUseResult") if isinstance(e.get("toolUseResult"), dict) else None
                if isinstance(structured, dict) and structured.get("structuredContent"):
                    res = structured["structuredContent"]
                is_preview = (("agentphone" in call["name"].lower() and not ti.get("confirm"))
                              or (isinstance(res, dict) and bool(res.get("confirmationRequired")))
                              or "plus confirm=true" in text)
                if is_preview and not b.get("is_error"):
                    if to:
                        previews.append(to)
                    continue
                row = {"to_number": to, "body": ti.get("body") or ti.get("message") or "", "sent_at": call["at"]}
                parsed = res if isinstance(res, dict) and (res.get("id") or res.get("error") or res.get("detail")) else _parse_sent_text(text)
                if b.get("is_error"):
                    low = text.lower()
                    if "outcome is unknown" in low or "timed out" in low:
                        row.update(timeout=True, error="timeout")
                    else:
                        m = CODE_RE.search(text)
                        row["error"] = {"code": m.group(1) if m else text[:160] or "tool error"}
                elif isinstance(parsed, dict):
                    row["to_number"] = parsed.get("to_number") or parsed.get("to") or to
                    row["id"] = parsed.get("id") or parsed.get("messageId")
                    row["status"] = parsed.get("status") or ("sent" if row["id"] else None)
                    if parsed.get("channel"):
                        row["channel"] = parsed["channel"]
                    if "error" in parsed or "detail" in parsed:
                        row["error"] = parsed.get("error") or parsed.get("detail")
                else:
                    unreadable += 1
                    continue
                if row.get("to_number"):
                    rows.append(row)
    unreadable += len(calls)  # calls that never got a result
    return rows, unreadable, previews
