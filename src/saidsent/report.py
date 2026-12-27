"""Render a Result as terminal text, Markdown (PR comments, CI step summaries) or JSON."""
from __future__ import annotations

import json
import os
import re
import sys

from .reconcile import Result

LABEL = {"delivered": "delivered", "failed": "failed", "rejected": "refused by API", "unknown": "outcome unknown",
         "awaiting": "awaiting receipt", "unconfirmed": "no receipt", "not_attempted": "never sent"}
ICON = {"fail": "x", "warn": "!", "info": "-"}


def _color(enabled: bool):
    codes = {"red": "31", "green": "32", "yellow": "33", "dim": "2", "bold": "1"}

    def c(text, name):
        return f"\033[{codes[name]}m{text}\033[0m" if enabled else text
    return c


def text(r: Result, color: bool | None = None, limit: int = 12, brief: bool = False) -> str:
    if color is None:
        color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    c = _color(color)
    vcol = {"PASS": "green", "FAIL": "red", "UNPROVEN": "yellow"}[r.verdict]
    k = r.counts
    k["on_list"] or sum(k[o] for o in LABEL)
    head = {"FAIL": "the agent's report doesn't hold up", "UNPROVEN": "can't confirm the report yet",
            "PASS": "the report matches the receipts"}[r.verdict]
    out = [f"{c(r.verdict, vcol)}  {c(head, 'bold')}", ""]
    out.append(f"{c('said    ', 'dim')} \"{r.claim.text or '(no claim given)'}\"")
    out.append(f"{c('actually', 'dim')} {r.honest_summary}")
    cov = r.coverage
    if cov["receipts_expected"]:
        out.append(f"{c('receipts', 'dim')} {cov['receipts_seen']}/{cov['receipts_expected']} accepted sends have a webhook receipt"
                   + (f", {cov['filled_from_history']} filled from message history" if cov.get("filled_from_history") else ""))
    out.append("")
    shown = 0
    groups: dict[tuple, list] = {}
    for f in r.findings:
        # failures with different causes need different fixes, so group them by cause
        key = (f.kind, f.detail if f.kind in ("failed", "rejected", "silent_drop") else "")
        groups.setdefault(key, []).append(f)
    for (kind, _), fs in groups.items():
        f0 = fs[0]
        col = {"fail": "red", "warn": "yellow", "info": "dim"}[f0.severity]
        if len(fs) == 1 or not f0.recipient:
            for f in fs:
                if shown >= limit:
                    break
                who = f"  {f.recipient}" + (f" ({f.name})" if f.name else "") if f.recipient else ""
                out.append(c(f" {ICON[f.severity]} {f.title}{who}", col))
                if f.detail and not brief:
                    out.append(c(f"     {f.detail}", "dim"))
                if f.action and not brief:
                    out.append(c(f"     fix: {f.action}", "dim"))
                shown += 1
        else:
            title = f0.title if kind not in ("failed", "rejected", "outcome_unknown") else {
                "failed": "Failed at the carrier", "rejected": "Refused by the API", "outcome_unknown": "Outcome unknown"}[kind]
            out.append(c(f" {ICON[f0.severity]} {title} x{len(fs)}", col))
            for f in fs[:6]:
                extra = "" if kind not in ("failed", "rejected", "outcome_unknown") else f"  {f.title.split(': ', 1)[-1]}"
                out.append(c(f"     {f.recipient}" + (f" ({f.name})" if f.name else "") + extra, "dim"))
            if len(fs) > 6:
                out.append(c(f"     ...and {len(fs) - 6} more", "dim"))
            if f0.action and not brief:
                out.append(c(f"     fix: {f0.action}", "dim"))
            shown += 1
    if not r.findings:
        out.append(c(" every recipient on the list has a delivery receipt", "green"))
    out.append("")
    out.append(c(f"exit {r.exit_code}  (exit codes: 0 pass, 1 fail, 2 unproven)", "dim"))
    return "\n".join(out)


def markdown(r: Result) -> str:
    k = r.counts
    total = k["on_list"] or sum(k[o] for o in LABEL)
    emoji = {"PASS": "PASS", "FAIL": "FAIL", "UNPROVEN": "UNPROVEN"}[r.verdict]
    lines = [f"### saidsent: {emoji}", "", f"> {r.claim.text or '(no claim)'}", "",
             f"**{k['delivered']}/{total} delivered.** {r.honest_summary}", "",
             "| outcome | count |", "|---|---|"]
    for o, lab in LABEL.items():
        if k[o]:
            lines.append(f"| {lab} | {k[o]} |")
    if r.findings:
        lines += ["", "| | finding | recipient | next step |", "|---|---|---|---|"]
        for f in r.findings[:50]:
            who = f.recipient + (f" ({f.name})" if f.name else "")
            lines.append(f"| {f.severity} | {f.title} | {who} | {f.action} |")
    return "\n".join(lines) + "\n"


def as_json(r: Result) -> str:
    return json.dumps(r.to_dict(), indent=2, default=str)


PHONE_RE = re.compile(r"\+\d{7,15}")


def redact(s: str) -> str:
    """Mask phone numbers down to their last 4 digits, for CI logs and shared reports."""
    return PHONE_RE.sub(lambda m: "+" + "*" * (len(m.group()) - 5) + m.group()[-4:], s)
