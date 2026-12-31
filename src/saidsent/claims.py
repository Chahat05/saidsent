"""Turn what an agent said it did into something checkable.

"Texted all 40 customers about the delay."     -> count=40, scope=all, verb=sent
"Sent the reminder to everyone on the list."    -> count=None, scope=all
"Messaged +1 415 555 0101 and +1 415 555 0102"   -> recipients={...}
"Delivered to 38 of 40, 2 failed"               -> count=38, delivered_claimed=True

The parser is deliberately small and literal. When it can't find a number or a scope it says so
(`understood=False`) instead of guessing, and the reconciler treats the claim as "unknown".
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .events import norm_phone

WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "a dozen": 12,
}
VERBS = (r"text(?:ed)?|messag(?:ed|e)|sent|send|notif(?:ied|y)|reach(?:ed)?|contact(?:ed)?|"
         r"ping(?:ed)?|remind(?:ed)?|deliver(?:ed)?|sms(?:'d|ed)?|imessag(?:ed|e)|blast(?:ed)?|"
         r"follow(?:ed)? up with|got (?:a |the )?(?:text|message) (?:out )?to")
NOUNS = (r"customers?|clients?|people|recipients?|users?|contacts?|leads?|patients?|guests?|members?|"
         r"numbers?|subscribers?|tenants?|drivers?|attendees?|folks|parents?|students?|candidates?")
NUM = r"(\d{1,6}|" + "|".join(sorted(WORDS, key=len, reverse=True)) + r")"
PHONE = re.compile(r"(?<![\w+])(\+?1?[\s.-]?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4})(?!\d)")
SEND_WORD = re.compile(r"\b(" + VERBS + r")\b", re.I)


@dataclass
class Claim:
    text: str
    understood: bool = False
    count: int | None = None
    scope_all: bool = False
    recipients: set[str] = field(default_factory=set)
    delivered_claimed: bool = False
    count_is_success: bool = False
    admits_failures: int = 0
    admits_pending: int = 0

    def to_dict(self) -> dict:
        return {"text": self.text, "understood": self.understood, "count": self.count,
                "scope_all": self.scope_all, "recipients": sorted(self.recipients),
                "delivered_claimed": self.delivered_claimed, "admits_failures": self.admits_failures,
                "admits_pending": self.admits_pending}


def _num(tok: str) -> int:
    tok = tok.lower()
    return int(tok) if tok.isdigit() else WORDS[tok]


def mentions_sending(text: str) -> bool:
    return bool(SEND_WORD.search(text or ""))


def parse(text: str, default_country: str | None = None) -> Claim:
    """Parse a free-text claim. Also accepts a JSON object {"count":..,"recipients":[..],"all":bool}."""
    raw = (text or "").strip()
    c = Claim(text=raw)
    if raw.startswith("{"):
        try:
            j = json.loads(raw)
            c.count = j.get("count")
            c.scope_all = bool(j.get("all"))
            c.recipients = {norm_phone(x, default_country) for x in j.get("recipients", []) if norm_phone(x)}
            c.delivered_claimed = bool(j.get("delivered"))
            c.understood = c.count is not None or c.scope_all or bool(c.recipients)
            return c
        except (json.JSONDecodeError, AttributeError):
            pass
    t = " " + raw.lower().replace("\u2019", "'") + " "

    # "38 of 40", "38/40": the first number is what they say went out
    m = re.search(NUM + r"\s*(?:of|/|out of)\s*" + NUM + r"\b", t)
    if m and mentions_sending(t):
        c.count = _num(m.group(1))
        c.count_is_success = True
    # "texted all 40 customers", "sent 40 customers", "messaged all forty people"
    m2 = re.search(r"\b(?:" + VERBS + r")\b[^.\n]{0,40}?\b(?:all|every one of(?: the)?|each of(?: the)?)?\s*(?:the\s+)?"
                   + NUM + r"\s+(?:\w+\s+){0,2}?(?:" + NOUNS + r")\b", t)
    if c.count is None and m2:
        c.count = _num(m2.group(1))
    # "40 customers were texted", "40 messages sent"
    m3 = re.search(NUM + r"\s+(?:\w+\s+){0,2}?(?:" + NOUNS + r"|messages|texts|sms)\b[^.\n]{0,30}?\b(?:" + VERBS + r"|were|have been|got)", t)
    if c.count is None and m3:
        c.count = _num(m3.group(1))
    if re.search(r"\b(?:all|every|everyone|everybody|each)\b", t) and mentions_sending(t):
        c.scope_all = True
    if re.search(r"\bdeliver(?:ed|y)\b|\bgot (?:it|the message)\b|\breceived\b|\bconfirmed\b", t):
        c.delivered_claimed = True
    f = re.search(NUM + r"\s+(?:\w+\s+)?(?:failed|bounced|did ?n[o']t go through|undeliver\w*|could ?n[o']t be reached)", t)
    if f:
        c.admits_failures = _num(f.group(1))
    p = re.search(NUM + r"\s+(?:\w+\s+)?(?:pending|unconfirmed|still sending|not confirmed|awaiting)", t)
    if p:
        c.admits_pending = _num(p.group(1))
    for ph in PHONE.findall(raw):
        n = norm_phone(ph, default_country)
        if len(n) >= 11 and n.startswith("+"):
            c.recipients.add(n)
    c.understood = c.count is not None or c.scope_all or bool(c.recipients)
    return c


def from_transcript(path: str | Path) -> str:
    """Assistant text from a Claude Code JSONL transcript after the last real user prompt."""
    entries = []
    for line in Path(path).read_text(errors="replace").splitlines():
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue

    def text_of(content):
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
        return ""

    start = 0
    for i, e in enumerate(entries):
        if e.get("type") != "user":
            continue
        content = (e.get("message") or {}).get("content")
        if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            continue
        tx = text_of(content)
        if tx and "saidsent" not in tx and not tx.startswith("Stop hook"):
            start = i
    out = [text_of((e.get("message") or {}).get("content")) for e in entries[start:] if e.get("type") == "assistant"]
    return "\n".join(t for t in out if t.strip())
