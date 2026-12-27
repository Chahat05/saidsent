"""Load and normalize the three kinds of evidence saidsent reconciles.

1. Sends: what the messaging API accepted. Shaped like AgentPhone's `POST /v1/messages` response
   (`id`, `status`, `channel`, `from_number`, `to_number`), one JSON object per line. Twilio style
   (`sid`, `to`, `status`) is accepted too.
2. Events: delivery-status webhooks. Shaped like AgentPhone's `agent.message_delivered`,
   `agent.message_read` and `agent.message_failed` envelope (`event`, `channel`, `timestamp`,
   `data.messageId`, `data.to`, `data.status`, `data.code`, `data.failureReason`). Generic
   `{"messageId", "status"}` rows with statuses like queued / sent / delivered / undelivered /
   failed / carrier_filtered are accepted too.
3. History (optional): message records as returned by `GET /v1/conversations/{id}/messages`
   (`id`, `toNumber`, `direction`, `status`, `failureReason`, `errorCode`, `deliveredChannel`).
   Used as a second source of truth when a webhook never arrived.

Every loader takes a path to a JSONL file, a JSON array file, or an already parsed list.
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

# status -> (normalized state, is terminal)
STATUS_MAP = {
    "queued": "pending", "accepted": "pending", "scheduled": "pending", "sending": "pending",
    "sent": "sent",
    "delivered": "delivered", "read": "read",
    "failed": "failed", "undelivered": "failed", "rejected": "failed", "canceled": "failed",
    "carrier_filtered": "failed", "filtered": "failed", "blocked": "failed",
}
EVENT_MAP = {
    "agent.message_delivered": "delivered",
    "agent.message_read": "read",
    "agent.message_failed": "failed",
}
TERMINAL = {"delivered", "read", "failed"}


_PHONEISH = re.compile(r"\+?[\d\s().\-]{7,}")


def is_phone(key: str) -> bool:
    """True for a normalized E.164 key, False for group ids and other identifiers."""
    return bool(re.fullmatch(r"\+\d{7,15}", key or ""))


def norm_phone(raw: Any) -> str:
    """E.164-ish key for comparing recipients. Group ids, WhatsApp ids and other identifiers are kept as is."""
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    if not _PHONEISH.fullmatch(s):
        # Not a phone number: a group id (AgentPhone says not to assume a grp_ prefix), a WhatsApp
        # user id (wa_user:...), or another provider identifier. Compare it exactly, never mangle it.
        return s
    digits = re.sub(r"\D", "", s)
    if len(digits) == 10:  # bare US/Canada number
        digits = "1" + digits
    return "+" + digits


def parse_ts(raw: Any) -> datetime | None:
    if raw in (None, ""):
        return None
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(float(raw), tz=timezone.utc)
    s = str(raw).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _rows(src: Any) -> list[dict]:
    if src is None:
        return []
    if isinstance(src, list):
        return [r for r in src if isinstance(r, dict)]
    p = Path(src)
    text = p.read_text(encoding="utf-8")
    if text.lstrip().startswith(("[", "{")):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None  # not one document: fall through to JSONL
        if isinstance(data, list):
            return [r for r in data if isinstance(r, dict)]
        if isinstance(data, dict):
            for key in ("data", "items", "messages", "events"):
                if isinstance(data.get(key), list):
                    return [r for r in data[key] if isinstance(r, dict)]
            return [data]
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            raise ValueError(f"{p}:{n}: not valid JSON ({e.msg})") from None
        if isinstance(obj, dict):
            out.append(obj)
    return out


@dataclass
class Recipient:
    phone: str
    name: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class Send:
    message_id: str
    to: str
    status: str
    channel: str = ""
    sent_at: datetime | None = None
    body: str = ""
    error: str = ""
    http_status: int | None = None
    raw: dict = field(default_factory=dict)


@dataclass
class StatusEvent:
    message_id: str
    state: str
    at: datetime | None
    to: str = ""
    code: str = ""
    reason: str = ""
    channel: str = ""
    source: str = "webhook"  # webhook | history
    delivery_id: str = ""
    raw: dict = field(default_factory=dict)


def load_audience(src: Any) -> list[Recipient]:
    """Who the agent was supposed to message. CSV with a phone column (phone/number/to/mobile), or JSON."""
    if src is None:
        return []
    if isinstance(src, list):
        rows = src
    else:
        p = Path(src)
        text = p.read_text(encoding="utf-8")
        if p.suffix.lower() == ".csv" or not text.lstrip().startswith(("[", "{")):
            rows = list(csv.DictReader(io.StringIO(text)))
        else:
            rows = _rows(p)
    out, seen = [], set()
    for r in rows:
        if isinstance(r, str):
            r = {"phone": r}
        low = {str(k).lower().strip(): v for k, v in r.items()}
        phone = next((low[k] for k in ("phone", "number", "phone_number", "to", "mobile", "to_number") if low.get(k)), "")
        key = norm_phone(phone)
        if not key or key in seen:
            continue
        seen.add(key)
        name = low.get("name") or " ".join(x for x in (low.get("first_name"), low.get("last_name")) if x) or ""
        out.append(Recipient(phone=key, name=str(name), extra=r))
    return out


def load_sends(src: Any) -> list[Send]:
    out = []
    for r in _rows(src):
        if r.get("direction") == "inbound":
            continue
        mid = r.get("id") or r.get("messageId") or r.get("sid") or r.get("message_id")
        to = r.get("to_number") or r.get("toNumber") or r.get("to")
        if not to:
            continue
        status = str(r.get("status") or "sent").lower()
        state = STATUS_MAP.get(status, status)
        err = r.get("error")
        http = r.get("http_status") or r.get("httpStatus")
        code = ""
        if isinstance(err, dict):
            code = str(err.get("code") or err.get("detail") or err.get("message") or "")
        elif err:
            code = str(err)
        if r.get("detail") and not code:
            code = str(r["detail"])
        if code or (isinstance(http, int) and http >= 400) or r.get("timeout"):
            # The API answered with an error, or never answered. Per AgentPhone's error guide,
            # DELIVERY_UNCONFIRMED (409), timeouts and 5xx on a send mean "outcome unknown",
            # everything else means the request was refused and nothing went out.
            unknown = ("DELIVERY_UNCONFIRMED" in code or r.get("timeout")
                       or (isinstance(http, int) and (http >= 500 or http == 408))
                       or code.endswith("PROVIDER_ERROR"))
            state = "unknown" if unknown else "rejected"
            if "DELIVERY_UNCONFIRMED" in code:
                code = "DELIVERY_UNCONFIRMED"
            code = code or ("timeout" if r.get("timeout") else f"HTTP {http}")
        out.append(Send(message_id=str(mid or ""), to=norm_phone(to), status=state, error=code,
                        http_status=http if isinstance(http, int) else None,
                        channel=str(r.get("channel") or ""),
                        sent_at=parse_ts(r.get("sent_at") or r.get("createdAt") or r.get("date_created")
                                         or r.get("timestamp")),
                        body=str(r.get("body") or r.get("message") or ""), raw=r))
    return out


def _event_from(r: dict, source: str) -> StatusEvent | None:
    if "event" in r and isinstance(r.get("data"), dict):  # AgentPhone envelope
        d = r["data"]
        state = EVENT_MAP.get(r["event"])
        if state is None:
            st = str(d.get("status") or "").lower()
            if r["event"].startswith("agent.message") and d.get("direction") == "inbound":
                return None
            state = STATUS_MAP.get(st)
        if state is None:
            return None
        at = parse_ts(d.get("deliveredAt") or d.get("readAt") or d.get("failedAt") or r.get("timestamp"))
        return StatusEvent(message_id=str(d.get("messageId") or ""), state=state, at=at,
                           to=norm_phone(d.get("to")), code=str(d.get("code") or ""),
                           reason=str(d.get("failureReason") or ""), channel=str(r.get("channel") or ""),
                           source=source, delivery_id=str(r.get("_webhook_id") or r.get("webhookId") or ""),
                           raw=r)
    # flat rows: generic status callbacks or message-history records
    if r.get("direction") == "inbound":
        return None
    st = str(r.get("status") or r.get("MessageStatus") or "").lower()
    state = STATUS_MAP.get(st)
    if state is None:
        return None
    mid = r.get("messageId") or r.get("id") or r.get("sid") or r.get("MessageSid")
    code = r.get("code") or r.get("errorCode") or r.get("ErrorCode") or ""
    reason = r.get("failureReason") or r.get("reason") or ""
    if st in ("carrier_filtered", "filtered") and not reason:
        reason = "carrier filtered"
    if st == "undelivered" and not reason:
        reason = "undelivered"
    return StatusEvent(message_id=str(mid or ""), state=state,
                       at=parse_ts(r.get("timestamp") or r.get("receivedAt") or r.get("updatedAt")),
                       to=norm_phone(r.get("toNumber") or r.get("to")), code=str(code), reason=str(reason),
                       channel=str(r.get("deliveredChannel") or r.get("channel") or ""), source=source, raw=r)


def load_events(src: Any, source: str = "webhook") -> list[StatusEvent]:
    """Delivery events, de-duplicated by webhook delivery id (retries keep the same X-Webhook-ID)."""
    out, seen = [], set()
    for r in _rows(src):
        ev = _event_from(r, source)
        if ev is None:
            continue
        if ev.delivery_id:
            if ev.delivery_id in seen:
                continue
            seen.add(ev.delivery_id)
        out.append(ev)
    return out


def load_history(src: Any) -> list[StatusEvent]:
    return load_events(src, source="history")


def iter_jsonl(items: Iterable[dict]) -> str:
    return "".join(json.dumps(i, separators=(",", ":")) + "\n" for i in items)
