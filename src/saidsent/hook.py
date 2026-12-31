"""Claude Code Stop hook.

When Claude is about to finish a turn in which it said it sent messages, saidsent checks that
claim against the receipts. If the claim is false, or someone was texted twice or texted by
mistake, it blocks the stop once and tells Claude exactly what to correct. It never blocks twice
in a row (stop_hook_active), and a broken hook never blocks: it exits 0 with a note for the user.

Config lives in .saidsent.json at the project root:
    {"audience": "customers.csv", "events": "events.jsonl", "history": null,
     "sends": null, "grace_minutes": 10}
With no "sends" file, sends are read from the session transcript (MCP send tool calls).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from . import claims
from .check import load_config, run
from .transcript import sends_and_previews

MESSAGING = re.compile(r"\b(text\w*|sms|imessag\w*|messag\w*|whatsapp)\b", re.I)


def handle(payload: dict) -> dict | None:
    root = Path(payload.get("cwd") or ".")
    cfg = load_config(root)
    text = payload.get("last_assistant_message") or ""
    tp = payload.get("transcript_path")
    if not text and tp and Path(tp).exists():
        text = claims.from_transcript(tp)
    sends, unreadable, previews = None, 0, []
    if tp and Path(tp).exists():
        sends, unreadable, previews = sends_and_previews(tp)
    if not sends and not previews:
        # Nothing was sent through a tool this turn. Only check when there is a sends log on disk
        # AND the summary makes a countable claim about messaging, so an unrelated "I sent the PR"
        # never trips the hook.
        c = claims.parse(text)
        if not (cfg.get("sends") or cfg.get("events")) or not c.understood or not MESSAGING.search(text):
            return None
        sends = cfg.get("sends")
    has_receipts = bool(cfg.get("events") or cfg.get("history"))
    # With no receipt source, judge only what the transcript can prove (previews, API errors,
    # duplicates, counts). Accepted sends then stay "awaiting" instead of "unconfirmed".
    grace = float(cfg.get("grace_minutes", 10)) if has_receipts else 1e9
    r = run(text, audience=cfg.get("audience"), sends=sends, events=cfg.get("events"),
            history=cfg.get("history"), grace_minutes=grace,
            strict=bool(cfg.get("strict", False)), previewed=previews,
            default_country=cfg.get("default_country"))
    note = f" ({unreadable} send calls in the transcript could not be read)" if unreadable else ""
    if not has_receipts:
        note += " (no receipts configured, so this checks API responses only; add events to .saidsent.json)"
    if r.verdict == "FAIL" and not payload.get("stop_hook_active"):
        lines = []
        for f in r.findings:
            if f.severity != "fail":
                continue
            who = f" {f.recipient}" + (f" ({f.name})" if f.name else "") if f.recipient else ""
            lines.append(f"- {f.title}{who}" + (f". {f.detail}" if f.kind == "claim_false" else ""))
            if len(lines) >= 12:
                break
        return {"decision": "block", "reason": (
            "saidsent checked your summary against the delivery receipts and it doesn't hold up:\n"
            + "\n".join(lines) + note +
            f"\n\nWhat actually happened: {r.honest_summary}\n"
            "Before finishing, tell the user plainly what was and wasn't delivered, using those numbers. "
            "Do not resend anything to fix this unless the user asks: resending after an unclear outcome "
            "can text people twice.")}
    if r.verdict == "UNPROVEN":
        return {"systemMessage": f"saidsent: can't confirm yet. {r.honest_summary}{note}"}
    if r.verdict == "FAIL":
        return {"systemMessage": f"saidsent: still doesn't match the receipts. {r.honest_summary}{note}"}
    return {"systemMessage": f"saidsent: checked. {r.honest_summary}{note}"}


def main(stdin=None) -> int:
    raw = (stdin or sys.stdin).read()
    try:
        out = handle(json.loads(raw or "{}"))
    except Exception as e:  # never break the user's session
        out = {"systemMessage": f"saidsent hook error (not blocking): {type(e).__name__}: {e}"}
    if out:
        print(json.dumps(out))
    return 0
