import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

from saidsent.webhook import Sink, sign, verify

SECRET = "whsec_test"


def test_sign_verify_roundtrip_and_rejections():
    body = b'{"event":"agent.message_delivered"}'
    ts, sig = sign(body, SECRET)
    assert verify(body, sig, ts, SECRET)
    assert not verify(body + b" ", sig, ts, SECRET)               # tampered body
    assert not verify(body, sig, ts, "other")                     # wrong secret
    assert not verify(body, sig, str(int(ts) - 301), SECRET)      # stale
    assert not verify(body, "sha256=zz", ts, SECRET)              # malformed
    assert not verify(body, sig, "", SECRET)


def test_matches_agentphone_reference_vector():
    # same construction as the docs' Python example: hmac(secret, f"{ts}.".encode() + raw)
    import hashlib, hmac
    body, ts = b'{"a":1}', "1766070000"
    ref = "sha256=" + hmac.new(SECRET.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert sign(body, SECRET, ts)[1] == ref
    assert verify(body, ref, ts, SECRET, now=1766070000)


def test_sink_dedupes_by_webhook_id(tmp_path):
    out = tmp_path / "events.jsonl"
    sink = Sink(out, SECRET)
    body = json.dumps({"event": "agent.message_delivered", "data": {"messageId": "m1"}}).encode()
    ts, sig = sign(body, SECRET)
    h = {"X-Webhook-Signature": sig, "X-Webhook-Timestamp": ts, "X-Webhook-ID": "dlv_1"}
    assert sink.handle(body, h) == (200, "ok")
    assert sink.handle(body, h) == (200, "duplicate")
    assert Sink(out, SECRET).handle(body, h) == (200, "duplicate")  # survives a restart
    assert sink.handle(body, {**h, "X-Webhook-Signature": "sha256=" + "0" * 64})[0] == 401
    assert len(out.read_text().splitlines()) == 1


def test_live_server_roundtrip(tmp_path, monkeypatch):
    out = tmp_path / "e.jsonl"
    sink = Sink(out, SECRET)
    from http.server import BaseHTTPRequestHandler

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            code, msg = sink.handle(raw, dict(self.headers))
            self.send_response(code); self.end_headers(); self.wfile.write(msg.encode())

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    body = b'{"event":"agent.message_failed","data":{"messageId":"m9","status":"failed"}}'
    ts, sig = sign(body, SECRET)
    req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/", data=body, method="POST",
                                 headers={"X-Webhook-Signature": sig, "X-Webhook-Timestamp": ts, "X-Webhook-ID": "d9"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never route localhost via a proxy
    with opener.open(req) as r:
        assert r.status == 200
    srv.shutdown()
    assert json.loads(out.read_text())["_webhook_id"] == "d9"
