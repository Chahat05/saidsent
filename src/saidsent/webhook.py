"""Collect delivery receipts: a tiny signed-webhook receiver that appends events to a JSONL file.

Signature scheme as documented by AgentPhone
(https://docs.agentphone.ai/documentation/guides/webhooks#security): HMAC-SHA256 over
"{X-Webhook-Timestamp}.{raw body}" with the webhook secret, sent as "sha256=<hex>" in
X-Webhook-Signature, timestamp within 5 minutes. Retries keep the same X-Webhook-ID, so the
receiver records each delivery id once.

    saidsent listen --port 3000 --out events.jsonl      # secret from AGENTPHONE_WEBHOOK_SECRET
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def sign(raw_body: bytes, secret: str, timestamp: str | None = None) -> tuple[str, str]:
    ts = timestamp or str(int(time.time()))
    digest = hmac.new(secret.encode(), ts.encode() + b"." + raw_body, hashlib.sha256).hexdigest()
    return ts, "sha256=" + digest


def verify(raw_body: bytes, signature: str, timestamp: str, secret: str, now: float | None = None,
           tolerance: int = 300) -> bool:
    if not isinstance(raw_body, bytes) or not secret:
        return False
    if not isinstance(timestamp, str) or not re.fullmatch(r"[0-9]{1,12}", timestamp):
        return False
    if not isinstance(signature, str) or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature):
        return False
    if abs((now if now is not None else time.time()) - int(timestamp)) > tolerance:
        return False
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest("sha256=" + expected, signature)


class Sink:
    """Appends verified events to a JSONL file, once per webhook delivery id."""

    def __init__(self, out: Path, secret: str):
        self.out, self.secret = Path(out), secret
        self.lock = threading.Lock()
        self.seen: set[str] = set()
        if self.out.exists():
            for line in self.out.read_text().splitlines():
                try:
                    wid = json.loads(line).get("_webhook_id")
                except json.JSONDecodeError:
                    continue
                if wid:
                    self.seen.add(wid)

    def handle(self, raw: bytes, headers: dict) -> tuple[int, str]:
        h = {k.lower(): v for k, v in headers.items()}
        if not verify(raw, h.get("x-webhook-signature", ""), h.get("x-webhook-timestamp", ""), self.secret):
            return 401, "bad signature"
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            return 400, "not json"
        wid = h.get("x-webhook-id", "")
        with self.lock:
            if wid and wid in self.seen:
                return 200, "duplicate"
            if wid:
                self.seen.add(wid)
                obj["_webhook_id"] = wid
            with self.out.open("a") as f:
                f.write(json.dumps(obj, separators=(",", ":")) + "\n")
        return 200, "ok"


def serve(port: int, out: str, secret: str | None = None) -> None:
    secret = secret or os.environ.get("AGENTPHONE_WEBHOOK_SECRET", "")
    if not secret:
        raise SystemExit("set AGENTPHONE_WEBHOOK_SECRET (the secret returned by POST /v1/webhooks)")
    sink = Sink(Path(out), secret)

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            code, msg = sink.handle(raw, dict(self.headers))
            self.send_response(code)
            self.end_headers()
            self.wfile.write(msg.encode())

        def log_message(self, *a):
            pass

    print(f"saidsent: listening on :{port}, writing verified events to {out}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
