"""saidsent MCP server (stdio).

Gives the agent a way to check itself before it reports back: after a batch of sends, call
`verify_sends` with the summary you are about to give the user. It returns the verdict, the
counts, every problem with its next step, and the honest one-line summary to use instead.

Paths default to .saidsent.json in SAIDSENT_ROOT (or the working directory).
"""
from __future__ import annotations

import os
from pathlib import Path

from .check import load_config, run
from .claims import parse


def _cfg() -> dict:
    root = os.environ.get("SAIDSENT_ROOT")
    return load_config(Path(root) if root else None)


def verify_sends(summary: str, audience_path: str | None = None, sends_path: str | None = None,
                 events_path: str | None = None, history_path: str | None = None,
                 grace_minutes: float = 10, strict: bool = False, default_country: str | None = None) -> dict:
    """Check the summary you are about to give the user ("Texted all 40 customers") against the
    actual delivery receipts. Use the returned honest_summary if the verdict is not PASS. Do not
    resend messages to fix a failure without asking the user: an unclear send may already have gone out.
    default_country (US, IN, GB...) is for numbers written without a country code, like 09949015486."""
    cfg = _cfg()
    r = run(summary, audience=audience_path or cfg.get("audience"), sends=sends_path or cfg.get("sends"),
            events=events_path or cfg.get("events"), history=history_path or cfg.get("history"),
            grace_minutes=grace_minutes, strict=strict,
            default_country=default_country or cfg.get("default_country"))
    return {"verdict": r.verdict, "honest_summary": r.honest_summary, "counts": r.counts,
            "coverage": r.coverage, "findings": [f.to_dict() for f in r.findings[:40]],
            "more_findings": max(0, len(r.findings) - 40)}


def recipient_status(phone: str, audience_path: str | None = None, sends_path: str | None = None,
                     events_path: str | None = None, history_path: str | None = None,
                     default_country: str | None = None) -> dict:
    """What happened to one recipient: every attempt, the final outcome, the failure reason and next step."""
    cfg = _cfg()
    dc = default_country or cfg.get("default_country")
    r = run("", audience=audience_path or cfg.get("audience"), sends=sends_path or cfg.get("sends"),
            events=events_path or cfg.get("events"), history=history_path or cfg.get("history"),
            default_country=dc)
    from .events import norm_phone
    key = norm_phone(phone, dc)
    rec = next((x for x in r.recipients if x.phone == key), None)
    if rec is None:
        return {"phone": key, "found": False}
    return {"found": True, **rec.__dict__,
            "findings": [f.to_dict() for f in r.findings if f.recipient == key]}


def parse_claim(summary: str) -> dict:
    """Show how saidsent reads a summary (count, 'all', named numbers) before relying on it."""
    return parse(summary).to_dict()


TOOLS = [verify_sends, recipient_status, parse_claim]


def build_server():
    try:  # mcp >= 2
        from mcp.server.mcpserver import MCPServer as Server
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp import FastMCP as Server
    server = Server("saidsent", instructions=(
        "saidsent checks claims about sent messages against delivery receipts. After sending messages "
        "and before telling the user what you did, call verify_sends with your summary. If the verdict "
        "is not PASS, tell the user the honest_summary instead."))
    for fn in TOOLS:
        server.tool()(fn)
    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
