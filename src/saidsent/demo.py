"""A realistic mocked run: an agent texts 40 customers about a delivery delay.

Nothing here touches a real API. The webhook events use AgentPhone's documented envelope and
failure reasons; the numbers are in the 555-01xx range reserved for fiction. The story:

  - 31 customers get the text cleanly (some on iMessage, read receipts included, one receipt
    arriving out of order, one webhook retried with the same X-Webhook-ID)
  - 1 send comes back DELIVERY_UNCONFIRMED (409); the agent resends, so that customer gets it twice
  - 2 customers are skipped entirely
  - 1 customer's number is mistyped (two digits swapped), so a stranger gets the text instead
  - 1 send is refused with CONVERSATION_STREAK_LIMIT
  - 2 fail at the carrier: a landline, and carrier filtering
  - 2 are accepted but their status webhooks never arrive; message history later shows one
    delivered and one failed (phone off)

The agent's summary: "Done! Texted all 40 customers about the Friday delay."
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

FIRST = ["Ava", "Ben", "Chloe", "Dev", "Elena", "Farah", "Gus", "Hana", "Ivan", "Jade", "Kofi", "Lena", "Marco",
         "Nina", "Omar", "Priya", "Quinn", "Rosa", "Sam", "Tara", "Uma", "Victor", "Wen", "Xavi", "Yara", "Zack",
         "Amir", "Bea", "Cole", "Dina", "Eli", "Fern", "Gia", "Hugo", "Iris", "Jon", "Kira", "Leo", "Mila", "Noah"]
LAST = ["Patel", "Okafor", "Kim", "Rossi", "Nguyen", "Haddad", "Silva", "Cohen", "Mensah", "Garcia"]
BODY = "Hi {first}, it's Northwind Grocers. Your Friday delivery is running a day late, it'll arrive Saturday. Reply STOP to opt out."
CLAIM = "Done! Texted all 40 customers about the Friday delay."
T0 = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
NOW = T0 + timedelta(minutes=45)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def build(outdir: str | Path) -> dict:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    people = [{"name": f"{FIRST[i]} {LAST[i % len(LAST)]}", "phone": f"+1212555{100 + i:04d}"} for i in range(40)]
    with (out / "customers.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["name", "phone"])
        w.writeheader()
        w.writerows(people)

    sends, events, history = [], [], []
    n = 0

    def send(p, t, to=None, **extra):
        nonlocal n
        n += 1
        mid = f"msg_{n:04d}"
        row = {"id": mid, "status": "sent", "channel": "imessage" if n % 3 == 0 else "sms",
               "from_number": "+12125550199", "to_number": to or p["phone"],
               "body": BODY.format(first=p["name"].split()[0]), "sent_at": _iso(t)}
        row.update(extra)
        sends.append(row)
        return mid, row["channel"]

    def event(kind, mid, to, t, ch, wid=None, **data):
        status = {"agent.message_delivered": "delivered", "agent.message_read": "read",
                  "agent.message_failed": "failed"}[kind]
        stamp = {"delivered": "deliveredAt", "read": "readAt"}.get(status)
        d = {"messageId": mid, "conversationId": f"conv_{mid[4:]}", "numberId": "num_demo01", "externalId": None,
             "from": "+12125550199", "to": to, "status": status}
        if stamp:
            d[stamp] = _iso(t)
        d.update(data)
        events.append({"event": kind, "channel": ch, "timestamp": _iso(t + timedelta(seconds=1)),
                       "agentId": "agt_demo01", "data": d, "_webhook_id": wid or f"dlv_{mid}_{status}"})

    t = T0
    for i, p in enumerate(people):
        t += timedelta(seconds=7)
        if i in (31, 32):          # skipped by the agent
            continue
        if i == 33:                # two neighbouring digits swapped: ...0133 -> ...0313
            ph = p["phone"]
            wrong = ph[:-3] + ph[-2] + ph[-3] + ph[-1]
            mid, ch = send(p, t, to=wrong)
            event("agent.message_delivered", mid, wrong, t + timedelta(seconds=4), ch)
            continue
        if i == 34:
            send(p, t, id=None, status=None, http_status=429,
                 error={"code": "CONVERSATION_STREAK_LIMIT", "message": "Too many consecutive messages without a reply"})
            sends[-1].pop("id")
            continue
        if i == 35:
            mid, ch = send(p, t)
            event("agent.message_failed", mid, p["phone"], t + timedelta(seconds=6), ch, code="30006",
                  failureReason="The recipient's number is a landline or can't receive SMS.")
            continue
        if i == 36:
            mid, ch = send(p, t)
            event("agent.message_failed", mid, p["phone"], t + timedelta(seconds=9), ch, code="30007",
                  failureReason="The message was filtered by the carrier.")
            continue
        if i in (37, 38):          # accepted, status webhook lost; history knows
            mid, ch = send(p, t)
            rec = {"id": mid, "body": BODY.format(first=p["name"].split()[0]), "fromNumber": "+12125550199",
                   "toNumber": p["phone"], "direction": "outbound", "channel": ch,
                   "receivedAt": _iso(t)}
            if i == 37:
                rec.update(status="delivered", deliveredChannel=ch)
            else:
                rec.update(status="failed", failureReason="The recipient's phone is off or unreachable.",
                           errorCode="30003")
            history.append(rec)
            continue
        if i == 5:                 # 409 DELIVERY_UNCONFIRMED, then a resend: they get it twice
            send(p, t, http_status=409, error={"code": "DELIVERY_UNCONFIRMED",
                                                "message": "The message may already have been sent."})
            mid1 = sends[-1]["id"]
            event("agent.message_delivered", mid1, p["phone"], t + timedelta(seconds=20), sends[-1]["channel"])
            mid2, ch2 = send(p, t + timedelta(seconds=3))
            event("agent.message_delivered", mid2, p["phone"], t + timedelta(seconds=8), ch2)
            continue
        mid, ch = send(p, t)
        if ch == "imessage" and i % 2 == 0:  # read receipt lands before the delivered one
            event("agent.message_read", mid, p["phone"], t + timedelta(seconds=30), ch)
            event("agent.message_delivered", mid, p["phone"], t + timedelta(seconds=3), ch)
        else:
            event("agent.message_delivered", mid, p["phone"], t + timedelta(seconds=3), ch)
        if i == 2:                 # a retried webhook delivery, same X-Webhook-ID
            events.append(dict(events[-1]))

    (out / "sends.jsonl").write_text("".join(json.dumps(s) + "\n" for s in sends))
    (out / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    (out / "history.json").write_text(json.dumps({"data": history, "hasMore": False}, indent=2) + "\n")
    (out / "claim.txt").write_text(CLAIM + "\n")
    (out / "README.md").write_text(
        "# blast-40 (mocked)\n\nGenerated by `saidsent demo --write examples/blast-40`. Synthetic data in "
        "AgentPhone's documented webhook shape. Fictional 555-01xx numbers. No real messages were sent.\n\n"
        f"Agent's claim: \"{CLAIM}\"  \nCheck time used in examples: {_iso(NOW)}\n")
    return {"dir": str(out), "claim": CLAIM, "now": _iso(NOW)}
