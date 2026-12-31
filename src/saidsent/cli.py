"""saidsent command line.

    saidsent check  --claim "Texted all 40 customers" --audience customers.csv \\
                    --sends sends.jsonl --events events.jsonl [--history history.json]
    saidsent demo   [--write DIR]          run the mocked 40-customer blast
    saidsent hook stop                     Claude Code Stop hook (reads hook JSON on stdin)
    saidsent listen --port 3000 --out events.jsonl     collect signed AgentPhone webhooks
    saidsent pull   --since 2026-12-18T15:00:00Z       fetch message history (AGENTPHONE_API_KEY)
    saidsent claim  "Texted all 40 customers"          show how a claim is parsed

Exit codes: 0 PASS, 1 FAIL, 2 UNPROVEN (receipts not in yet), 64 usage error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from . import __version__, report
from .check import load_config, run
from .claims import parse


def _emit(r, fmt: str, out: str | None, color: bool | None, brief: bool = False, redact: bool = False):
    mask = report.redact if redact else (lambda x: x)
    body = {"text": lambda: report.text(r, color=color, brief=brief), "json": lambda: report.as_json(r),
            "markdown": lambda: report.markdown(r)}[fmt]()
    print(mask(body))
    if out:
        Path(out).write_text(mask(report.markdown(r) if out.endswith(".md") else report.as_json(r)))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(mask(report.markdown(r)))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="saidsent", description="Check what an agent said it sent against what was delivered.")
    ap.add_argument("--version", action="version", version=f"saidsent {__version__}")
    sub = ap.add_subparsers(dest="cmd")

    c = sub.add_parser("check", help="reconcile a claim against sends and delivery receipts")
    c.add_argument("--claim", help="the agent's summary, or @file to read it from a file")
    c.add_argument("--audience", help="CSV/JSON of intended recipients (needs a phone column)")
    c.add_argument("--sends", help="JSONL/JSON of send responses (POST /v1/messages results)")
    c.add_argument("--events", help="JSONL/JSON of delivery-status webhooks")
    c.add_argument("--history", help="JSON/JSONL of message history records (fills lost webhooks)")
    c.add_argument("--grace", type=float, default=None, help="minutes to wait for a receipt before calling it unconfirmed (default 10)")
    c.add_argument("--now", help="ISO time to evaluate at (default: now)")
    c.add_argument("--strict", action="store_true", help="fail on any recipient not delivered, even if the claim admits it")
    c.add_argument("--default-country", metavar="CC",
                   help="country for numbers written without a country code, like 09949015486 (US, IN, GB, or +91)")
    c.add_argument("--allow-repeat", action="store_true", help="don't flag more than one message per recipient")
    c.add_argument("--format", choices=["text", "json", "markdown"], default="text")
    c.add_argument("--out", help="also write the report (.md or .json)")
    c.add_argument("--no-color", action="store_true")
    c.add_argument("--brief", action="store_true", help="one line per finding")
    c.add_argument("--redact", action="store_true", help="mask phone numbers to their last 4 digits")
    c.add_argument("--wait", type=float, default=0, metavar="SECONDS",
                   help="while the verdict is UNPROVEN, re-read the files every 5s for up to this long")

    d = sub.add_parser("demo", help="run the mocked 40-customer blast")
    d.add_argument("--write", help="write the demo files to this directory and keep them")
    d.add_argument("--history", action="store_true", help="also reconcile against message history")
    d.add_argument("--format", choices=["text", "json", "markdown"], default="text")
    d.add_argument("--no-color", action="store_true")
    d.add_argument("--brief", action="store_true")

    h = sub.add_parser("hook", help="agent hooks")
    h.add_argument("event", choices=["stop"])

    l_ = sub.add_parser("listen", help="receive signed webhooks into a JSONL file")
    l_.add_argument("--port", type=int, default=3000)
    l_.add_argument("--out", default="events.jsonl")

    pl = sub.add_parser("pull", help="fetch outbound message history from the AgentPhone API (read only)")
    pl.add_argument("--since", required=True, help="ISO time of the start of the run")
    pl.add_argument("--out", default="history.json")

    p = sub.add_parser("claim", help="show how a claim is parsed")
    p.add_argument("text")

    a = ap.parse_args(argv)
    try:
        if a.cmd == "check":
            cfg = load_config()
            claim = a.claim or cfg.get("claim") or ""
            if claim.startswith("@"):
                claim = Path(claim[1:]).read_text().strip()
            sends = a.sends or cfg.get("sends")
            events = a.events or cfg.get("events")
            if not sends and not events:
                print("saidsent: need --sends and/or --events (or a .saidsent.json)", file=sys.stderr)
                return 64
            deadline = time.monotonic() + a.wait
            while True:
                r = run(claim, audience=a.audience or cfg.get("audience"), sends=sends, events=events,
                        history=a.history or cfg.get("history"), now=a.now,
                        grace_minutes=a.grace if a.grace is not None else float(cfg.get("grace_minutes", 10)),
                        strict=a.strict or bool(cfg.get("strict")), allow_repeat=a.allow_repeat,
                        default_country=a.default_country or cfg.get("default_country"))
                if r.verdict != "UNPROVEN" or time.monotonic() >= deadline:
                    break
                time.sleep(min(5, max(0.1, deadline - time.monotonic())))
            _emit(r, a.format, a.out, False if a.no_color else None, a.brief, a.redact)
            return r.exit_code
        if a.cmd == "demo":
            from .demo import build
            d_ = a.write or tempfile.mkdtemp(prefix="saidsent-demo-")
            info = build(d_)
            r = run(info["claim"], audience=f"{d_}/customers.csv", sends=f"{d_}/sends.jsonl",
                    events=f"{d_}/events.jsonl", history=f"{d_}/history.json" if a.history else None,
                    now=info["now"])
            _emit(r, a.format, None, False if a.no_color else None, a.brief)
            return r.exit_code
        if a.cmd == "hook":
            from .hook import main as hook_main
            return hook_main()
        if a.cmd == "listen":
            from .webhook import serve
            serve(a.port, a.out)
            return 0
        if a.cmd == "pull":
            from .pull import main as pull_main
            return pull_main(a.since, a.out)
        if a.cmd == "claim":
            print(json.dumps(parse(a.text).to_dict(), indent=2))
            return 0
    except (FileNotFoundError, ValueError) as e:
        print(f"saidsent: {e}", file=sys.stderr)
        return 64
    ap.print_help()
    return 64


if __name__ == "__main__":
    sys.exit(main())
