"""Pull outbound message history from the AgentPhone API, to fill receipts a webhook never delivered.

Uses only documented read endpoints (https://docs.agentphone.ai/documentation/guides/messages):
    GET /v1/conversations?limit=&offset=                  -> {"data": [...], "hasMore": bool}
    GET /v1/conversations/{id}/messages?limit=&after=      -> {"data": [...], "hasMore": bool}

    AGENTPHONE_API_KEY=... saidsent pull --since 2026-12-18T15:00:00Z --out history.json

Reads only, never sends. Written against the public docs; it has not been run against a live
account (no paid key was used to build this), so treat the first real run as a check.
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from typing import Callable

from .events import parse_ts

API = "https://api.agentphone.ai"
Fetch = Callable[[str], dict]


def http_fetch(api_key: str, base: str = API) -> Fetch:
    def fetch(path: str) -> dict:
        req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {api_key}",
                                                           "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    return fetch


def pull(fetch: Fetch, since: str, max_pages: int = 50) -> list[dict]:
    """Every outbound message created at or after `since`, across all conversations."""
    out, offset = [], 0
    for _ in range(max_pages):
        page = fetch(f"/v1/conversations?limit=100&offset={offset}")
        convs = page.get("data", [])
        for conv in convs:
            last = parse_ts(conv.get("lastMessageAt"))
            if last and last < parse_ts(since):
                continue  # nothing new in this thread
            # The docs give `after`/`before` cursors but not the page order, so page either way:
            # oldest-first pages move `after` forward, newest-first pages move `before` back.
            params = {"limit": 200, "after": since}
            seen_ids: set = set()
            for _ in range(max_pages):
                mp = fetch(f"/v1/conversations/{conv['id']}/messages?{urllib.parse.urlencode(params)}")
                msgs = mp.get("data", [])
                fresh = [m for m in msgs if m.get("id") not in seen_ids]
                seen_ids.update(m.get("id") for m in msgs)
                for m in fresh:
                    if m.get("direction") == "outbound":
                        m.setdefault("conversationId", conv["id"])
                        out.append(m)
                stamps = [(parse_ts(m.get("receivedAt")), m.get("receivedAt")) for m in msgs if parse_ts(m.get("receivedAt"))]
                if not mp.get("hasMore") or not fresh or len(stamps) < 1:
                    break
                if stamps[0][0] <= stamps[-1][0]:      # oldest first
                    params["after"] = stamps[-1][1]
                else:                                  # newest first
                    params["before"] = stamps[-1][1]
        if not page.get("hasMore") or not convs:
            break
        offset += len(convs)
    seen, uniq = set(), []
    for m in out:
        if m.get("id") in seen:
            continue
        seen.add(m.get("id"))
        uniq.append(m)
    return uniq


def main(since: str, out: str) -> int:
    key = os.environ.get("AGENTPHONE_API_KEY")
    if not key:
        raise SystemExit("set AGENTPHONE_API_KEY")
    msgs = pull(http_fetch(key), since)
    with open(out, "w") as f:
        json.dump({"data": msgs}, f, indent=2)
    print(f"saidsent: wrote {len(msgs)} outbound messages to {out}")
    return 0
