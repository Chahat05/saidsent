import json
from datetime import datetime, timezone

import pytest

T0 = "2026-12-18T15:00:00Z"
NOW = datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc)


def ev(kind, mid, to, at="2026-12-18T15:00:05Z", wid=None, **data):
    status = {"agent.message_delivered": "delivered", "agent.message_read": "read",
              "agent.message_failed": "failed"}[kind]
    d = {"messageId": mid, "to": to, "status": status, **data}
    out = {"event": kind, "channel": "sms", "timestamp": at, "agentId": "agt_t", "data": d}
    if wid:
        out["_webhook_id"] = wid
    return out


def send(mid, to, at=T0, **kw):
    return {"id": mid, "status": "sent", "to_number": to, "sent_at": at, "body": "hi", **kw}


@pytest.fixture
def people():
    return [{"name": f"P{i}", "phone": f"+1212555{100 + i:04d}"} for i in range(5)]


@pytest.fixture
def demo_dir(tmp_path):
    from saidsent.demo import build
    return build(tmp_path / "demo")


@pytest.fixture
def write_jsonl(tmp_path):
    def w(name, rows):
        p = tmp_path / name
        p.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return str(p)
    return w
