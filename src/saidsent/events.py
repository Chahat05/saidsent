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


# ISO country -> (calling code, longest national number without the trunk zero)
COUNTRY_CODES = {
    "US": ("1", 10), "CA": ("1", 10), "PR": ("1", 10), "GB": ("44", 10), "UK": ("44", 10), "IE": ("353", 9),
    "IN": ("91", 10), "PK": ("92", 10), "BD": ("880", 10), "LK": ("94", 9), "NP": ("977", 10),
    "AU": ("61", 9), "NZ": ("64", 10), "SG": ("65", 8), "MY": ("60", 10), "PH": ("63", 10),
    "ID": ("62", 12), "TH": ("66", 9), "VN": ("84", 10), "JP": ("81", 10), "KR": ("82", 10),
    "CN": ("86", 11), "HK": ("852", 8), "AE": ("971", 9), "SA": ("966", 9), "IL": ("972", 9),
    "TR": ("90", 10), "EG": ("20", 10), "ZA": ("27", 9), "NG": ("234", 10), "KE": ("254", 9),
    "DE": ("49", 11), "FR": ("33", 9), "ES": ("34", 9), "IT": ("39", 10), "NL": ("31", 9),
    "BE": ("32", 9), "CH": ("41", 9), "AT": ("43", 11), "SE": ("46", 9), "NO": ("47", 8),
    "DK": ("45", 8), "FI": ("358", 10), "PL": ("48", 9), "PT": ("351", 9), "GR": ("30", 10),
    "BR": ("55", 11), "MX": ("52", 10), "AR": ("54", 10), "CO": ("57", 10), "CL": ("56", 9),
}


def country_code(country: Any) -> tuple[str, int] | None:
    """('91', 10) for 'IN', '+91' or '91'. None when no default country is set. ValueError if unknown."""
    if country in (None, ""):
        return None
    c = str(country).strip().upper()
    if c in COUNTRY_CODES:
        return COUNTRY_CODES[c]
    digits = c.lstrip("+")
    if digits.isdigit() and 1 <= len(digits) <= 3:
        known = {cc: n for cc, n in COUNTRY_CODES.values()}
        return digits, known.get(digits, 15 - len(digits))
    raise ValueError(f"unknown default country: {country!r} (use a two letter code like US, IN, GB or a calling code like +91)")


def norm_phone(raw: Any, default_country: Any = None) -> str:
    """E.164-ish key for comparing recipients. Group ids, WhatsApp ids and other identifiers are kept as is.

    default_country (US, IN, GB, +91...) says how to read numbers written the national way: a leading
    trunk zero ("09949015486") or no country code ("9949015486"). Without it, a 10 digit number is
    read as US/Canada, and a number that starts with a trunk zero can't be placed, so it is kept as
    written instead of being turned into a bogus "+0..." key.
    """
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    if not _PHONEISH.fullmatch(s):
        # Not a phone number: a group id (AgentPhone says not to assume a grp_ prefix), a WhatsApp
        # user id (wa_user:...), or another provider identifier. Compare it exactly, never mangle it.
        return s
    cc = country_code(default_country)
    digits = re.sub(r"\D", "", s)
    if s.startswith("+"):
        return "+" + digits if not digits.startswith("0") else s
    if digits.startswith("00"):  # international dialling prefix, as in 0044 or 0091
        digits = digits[2:]
        return "+" + digits if digits and not digits.startswith("0") else s
    if cc and cc[0] == "1" and digits.startswith("011"):  # North American international prefix
        return "+" + digits[3:]
    if digits.startswith("0"):  # national number with a trunk zero
        if not cc:
            return s
        return "+" + cc[0] + digits.lstrip("0")
    if cc:
        code, national = cc
        if len(digits) <= national:
            return "+" + code + digits
        return "+" + digits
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


def _rows(src: Any, keep_batches: bool = False) -> list[dict]:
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
            if keep_batches and _batch_entries(data) is not None:
                return [data]  # a whole batch send response: split per recipient by load_sends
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
    client_ref: str = ""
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
    client_ref: str = ""
    raw: dict = field(default_factory=dict)


REF_KEYS = ("clientReference", "client_reference", "clientRef", "client_ref", "clientMessageId", "client_message_id")
BATCH_KEYS = ("results", "messages", "recipients", "data")
TO_KEYS = ("to_number", "toNumber", "to", "phone", "number", "recipient", "msisdn")


def client_ref(*rows: Any) -> str:
    """The sender's own reference for a message, from the row itself or its metadata."""
    for r in rows:
        if not isinstance(r, dict):
            continue
        for k in REF_KEYS:
            if r.get(k):
                return str(r[k])
        meta = r.get("metadata") or r.get("meta")
        if isinstance(meta, dict):
            for k in ("ref", "reference", *REF_KEYS):
                if meta.get(k):
                    return str(meta[k])
    return ""


def load_audience(src: Any, default_country: Any = None) -> list[Recipient]:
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
        key = norm_phone(phone, default_country)
        if not key or key in seen:
            continue
        seen.add(key)
        name = low.get("name") or " ".join(x for x in (low.get("first_name"), low.get("last_name")) if x) or ""
        out.append(Recipient(phone=key, name=str(name), extra=r))
    return out


def _batch_entries(r: dict) -> list | None:
    """Per-recipient entries of a batch send response, or None if the row is a single send.

    A row counts as a batch when it has no recipient of its own and one of results / messages /
    recipients / data holds a list of per-recipient entries (or bare phone numbers)."""
    if any(r.get(k) and not isinstance(r.get(k), (list, dict)) for k in ("to_number", "toNumber", "to")):
        return None
    for k in BATCH_KEYS:
        v = r.get(k)
        if isinstance(v, list) and v and all(isinstance(x, (dict, str)) for x in v):
            if any(isinstance(x, str) or any(x.get(t) for t in TO_KEYS) for x in v):
                return v
    return None


def _send_from(r: dict, inherit: dict | None = None, default_country: Any = None) -> Send | None:
    inherit = inherit or {}
    mid = r.get("id") or r.get("messageId") or r.get("sid") or r.get("message_id")
    to = next((r[k] for k in TO_KEYS if r.get(k) and not isinstance(r[k], (list, dict))), None)
    if not to:
        return None
    in_batch = bool(inherit)
    status = str(r.get("status") or ("" if in_batch else "sent")).lower()
    state = STATUS_MAP.get(status, status)
    err = r.get("error") or (r.get("errorCode") or r.get("error_code") or r.get("errorMessage") if in_batch else None)
    http = r.get("http_status") or r.get("httpStatus") or r.get("statusCode")
    code = ""
    if isinstance(err, dict):
        code = str(err.get("code") or err.get("detail") or err.get("message") or "")
    elif err:
        code = str(err)
    if r.get("detail") and not code:
        code = str(r["detail"])
    if in_batch and not code and state == "failed":
        # A batch entry marked failed at submission: nothing went out for this person.
        code = str(r.get("failureReason") or r.get("reason") or r.get("code") or "batch entry failed")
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
    elif in_batch and not status:
        # No per-recipient status. The batch's own status says nothing about this person, so the
        # entry is accepted only if it carries a message id we can look receipts up by.
        if not mid:
            state, code = "unknown", "batch entry without status or message id"
        else:
            state = "sent"
    def get(*ks):
        for src in (r, inherit):
            for k in ks:
                v = src.get(k)
                if v and not isinstance(v, (list, dict)):
                    return v
        return None
    return Send(message_id=str(mid or ""), to=norm_phone(to, default_country), status=state, error=code,
                http_status=http if isinstance(http, int) else None,
                channel=str(get("channel") or ""),
                sent_at=parse_ts(get("sent_at", "createdAt", "date_created", "timestamp")),
                body=str(get("body", "message", "text") or ""),
                client_ref=client_ref(r, inherit) if in_batch else client_ref(r), raw=r)


def load_sends(src: Any, default_country: Any = None) -> list[Send]:
    """Send responses. A batch response is split into one Send per recipient, each judged by its own
    entry; the batch's top-level status ("sent", "accepted") is never taken as anyone's outcome."""
    out = []
    for r in _rows(src, keep_batches=True):
        if r.get("direction") == "inbound":
            continue
        entries = _batch_entries(r)
        if entries is None:
            s = _send_from(r, default_country=default_country)
            if s:
                out.append(s)
            continue
        top = {k: v for k, v in r.items() if k not in BATCH_KEYS and k not in ("status", "id", "error", "http_status")}
        top["_batch_id"] = r.get("id") or r.get("batchId") or r.get("batch_id") or ""
        top["_batch"] = True  # never empty, so entries are always read as batch entries
        for e in entries:
            bare = isinstance(e, str)
            if bare:
                e = {"to": e}
            if e.get("direction") == "inbound":
                continue
            s = _send_from(e, inherit=top, default_country=default_country)
            if s:
                if bare:
                    s.status, s.error = "unknown", "batch response without per-recipient results"
                out.append(s)
    return out


def _event_from(r: dict, source: str, default_country: Any = None) -> StatusEvent | None:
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
                           to=norm_phone(d.get("to"), default_country), code=str(d.get("code") or ""),
                           reason=str(d.get("failureReason") or ""), channel=str(r.get("channel") or ""),
                           source=source, delivery_id=str(r.get("_webhook_id") or r.get("webhookId") or ""),
                           client_ref=client_ref(d, r), raw=r)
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
                       to=norm_phone(r.get("toNumber") or r.get("to"), default_country),
                       code=str(code), reason=str(reason),
                       channel=str(r.get("deliveredChannel") or r.get("channel") or ""), source=source,
                       client_ref=client_ref(r), raw=r)


def load_events(src: Any, source: str = "webhook", default_country: Any = None) -> list[StatusEvent]:
    """Delivery events, de-duplicated by webhook delivery id (retries keep the same X-Webhook-ID)."""
    out, seen = [], set()
    for r in _rows(src):
        ev = _event_from(r, source, default_country)
        if ev is None:
            continue
        if ev.delivery_id:
            if ev.delivery_id in seen:
                continue
            seen.add(ev.delivery_id)
        out.append(ev)
    return out


def load_history(src: Any, default_country: Any = None) -> list[StatusEvent]:
    return load_events(src, source="history", default_country=default_country)


def iter_jsonl(items: Iterable[dict]) -> str:
    return "".join(json.dumps(i, separators=(",", ":")) + "\n" for i in items)
