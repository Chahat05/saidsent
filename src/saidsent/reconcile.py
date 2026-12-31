"""Join what the agent said, what it tried to send, and what the network reported.

Every recipient ends up in exactly one outcome:

    delivered      a delivery (or read) receipt says it arrived
    failed         accepted by the API, then failed at the carrier (with a category and next step)
    rejected       the API refused the send, so nothing went out (429 caps, 422, 403...)
    unknown        the API could not say whether it sent (DELIVERY_UNCONFIRMED, 5xx, timeout)
    awaiting       accepted, no receipt yet, still inside the grace window
    unconfirmed    accepted, no receipt, and the grace window has passed
    not_attempted  on the list, but the agent never tried (a silent drop)

On top of the outcomes, saidsent looks for things that hurt even when the claim is technically
true: the same person texted twice, a number that isn't on the list, a resend after an outcome the
provider says not to resend, and sends that show up in receipts but not in the agent's own log.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import taxonomy
from .claims import Claim
from .events import Recipient, Send, StatusEvent, is_phone, norm_phone

OUTCOMES = ("delivered", "failed", "rejected", "unknown", "awaiting", "unconfirmed", "not_attempted")
NOT_DELIVERED = ("failed", "rejected", "unknown", "unconfirmed", "not_attempted")


@dataclass
class Finding:
    kind: str           # silent_drop | failed | rejected | outcome_unknown | unconfirmed | duplicate |
                        # wrong_recipient | unsafe_resend | untracked_send | claim_false | claim_unproven |
                        # no_receipts | receipts_missing | unnormalised_number
    severity: str       # fail | warn | info
    title: str
    recipient: str = ""
    name: str = ""
    detail: str = ""
    action: str = ""
    message_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in ("", [], None)}


@dataclass
class RecipientResult:
    phone: str
    name: str
    outcome: str
    on_list: bool
    message_ids: list[str] = field(default_factory=list)
    attempts: int = 0
    reason: str = ""
    category: str = ""
    channel: str = ""
    evidence: str = ""   # webhook | history | api | none


@dataclass
class Result:
    verdict: str                       # PASS | FAIL | UNPROVEN
    exit_code: int
    claim: Claim
    counts: dict
    recipients: list[RecipientResult]
    findings: list[Finding]
    honest_summary: str
    coverage: dict
    now: datetime
    grace: timedelta

    def to_dict(self) -> dict:
        return {
            "verdict": self.verdict, "exit_code": self.exit_code, "claim": self.claim.to_dict(),
            "counts": self.counts, "coverage": self.coverage, "honest_summary": self.honest_summary,
            "findings": [f.to_dict() for f in self.findings],
            "recipients": [r.__dict__ for r in self.recipients],
            "now": self.now.isoformat(), "grace_seconds": int(self.grace.total_seconds()),
        }


def _claim_names(claim: Claim, audience: list[Recipient]) -> None:
    """'Texted Ava, Ben and Chloe' names recipients too. Match full names, or a first name that is
    unique on the list, written capitalised in the claim. Only when the claim has no count."""
    if claim.count is not None or claim.scope_all or not audience or not claim.text:
        return
    firsts: dict[str, list[Recipient]] = defaultdict(list)
    for r in audience:
        if r.name:
            firsts[r.name.split()[0]].append(r)
    for r in audience:
        if not r.name:
            continue
        first = r.name.split()[0]
        full_hit = re.search(rf"\b{re.escape(r.name)}\b", claim.text)
        first_hit = len(first) > 2 and len(firsts[first]) == 1 and re.search(rf"\b{re.escape(first)}\b", claim.text)
        if full_hit or first_hit:
            claim.recipients.add(r.phone)
    if claim.recipients:
        claim.understood = True


def _near_miss(a: str, b: str) -> bool:
    """One wrong digit or two swapped neighbours: the usual way an agent mangles a number."""
    if len(a) != len(b) or a == b:
        return False
    diff = [i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y]
    if len(diff) == 1:
        return True
    return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]


def _resolve(events: list[StatusEvent]) -> StatusEvent | None:
    """Final state of one message from its receipts.

    AgentPhone: receipts can arrive out of order, a read can come before its delivered, and on
    WhatsApp/RCS a message can fail after it was reported delivered, so a later failure wins.
    With no timestamps we stay conservative and let a failure win.
    """
    term = [e for e in events if e.state in ("delivered", "read", "failed")]
    if not term:
        return None
    # A history record is a snapshot of the message's current status, fetched after the fact, so a
    # terminal status there beats any webhook (which only says what was true when it fired).
    hist = [e for e in term if e.source == "history"]
    if hist:
        return hist[-1]
    if all(e.at for e in term):
        term.sort(key=lambda e: (e.at, e.state == "failed"))
        return term[-1]
    failed = [e for e in term if e.state == "failed"]
    return failed[-1] if failed else term[-1]


def reconcile(audience: list[Recipient], sends: list[Send], events: list[StatusEvent], claim: Claim,
              history: list[StatusEvent] | None = None, now: datetime | None = None,
              grace: timedelta = timedelta(minutes=10), strict: bool = False,
              allow_repeat: bool = False, previewed: list[str] | None = None,
              default_country: str | None = None) -> Result:
    history = history or []
    now = now or datetime.now(timezone.utc)
    names = {r.phone: r.name for r in audience}
    _claim_names(claim, audience)
    on_list = set(names)
    findings: list[Finding] = []

    by_mid: dict[str, list[StatusEvent]] = defaultdict(list)
    by_ref: dict[str, list[StatusEvent]] = defaultdict(list)
    for e in list(events) + list(history):
        if e.message_id:
            by_mid[e.message_id].append(e)
        if e.client_ref:
            by_ref[e.client_ref].append(e)
    known_mids = {s.message_id for s in sends if s.message_id}

    # Client references tie receipts to sends when the provider's message id is missing (a send that
    # timed out never got one back) or a receipt carries only the reference. Only the reference
    # counts: a receipt is never matched to a send by phone number and time.
    ref_sends: dict[str, list[Send]] = defaultdict(list)
    for s in sends:
        if s.client_ref:
            ref_sends[s.client_ref].append(s)
    for ref, group in ref_sends.items():
        evs = by_ref.get(ref, [])
        if not evs:
            continue
        foreign = [e for e in evs if e.message_id and e.message_id not in known_mids]
        provider_mids = list(dict.fromkeys(e.message_id for e in foreign))
        for s in group:
            if not s.message_id and len(provider_mids) == 1 and len([x for x in group if not x.message_id]) == 1:
                s.message_id = provider_mids[0]
                s.raw = {**s.raw, "_matched_by": "client_ref"}
                known_mids.add(s.message_id)
        target = next((s.message_id for s in group if s.message_id), "")
        if target:
            for e in evs:
                if not e.message_id:
                    e.message_id = target
                    by_mid[target].append(e)

    # Receipts for messages the agent never logged are still sends. Count them, and say so.
    untracked: dict[str, list[StatusEvent]] = defaultdict(list)
    for mid, evs in by_mid.items():
        if mid not in known_mids:
            untracked[mid] = evs
    all_sends = list(sends)
    for mid, evs in untracked.items():
        to = next((e.to for e in evs if e.to), "")
        if not to:
            continue
        first = min((e.at for e in evs if e.at), default=None)
        all_sends.append(Send(message_id=mid, to=to, status="sent", sent_at=first, raw={"_untracked": True}))
        findings.append(Finding("untracked_send", "warn", "Sent, but missing from the agent's own log",
                                recipient=to, name=names.get(to, ""), message_ids=[mid],
                                detail="A delivery receipt exists for a message the agent never reported sending.",
                                action="Make the agent log every send it makes, or find the second sender."))

    per: dict[str, list[Send]] = defaultdict(list)
    for s in all_sends:
        per[s.to].append(s)

    results: list[RecipientResult] = []
    typo_of: dict[str, str] = {}
    receipts_seen = receipts_expected = history_filled = 0

    previewed_set = {norm_phone(p, default_country) for p in (previewed or [])}
    universe = [r.phone for r in audience] + list(per) + ([] if audience else sorted(previewed_set))
    for phone in list(dict.fromkeys(universe)):
        attempts = sorted(per.get(phone, []), key=lambda s: s.sent_at or now)
        rr = RecipientResult(phone=phone, name=names.get(phone, ""), outcome="not_attempted",
                             on_list=phone in on_list, attempts=len(attempts),
                             message_ids=[s.message_id for s in attempts if s.message_id], evidence="none")
        best_rank = -1
        rank = {"delivered": 6, "awaiting": 4, "unconfirmed": 3, "unknown": 2.5, "failed": 2, "rejected": 1}
        accepted: list[tuple[Send, str]] = []
        for s in attempts:
            if s.status == "rejected":
                o, ev, cat, reason, src = "rejected", None, taxonomy.classify(code=s.error), s.error, "api"
            else:
                evs = by_mid.get(s.message_id, []) if s.message_id else []
                if s.status != "unknown":
                    receipts_expected += 1
                    if any(e.source == "webhook" for e in evs):
                        receipts_seen += 1
                    elif evs:
                        history_filled += 1
                ev = _resolve(evs)
                if ev is not None:
                    o = "delivered" if ev.state in ("delivered", "read") else "failed"
                    cat = taxonomy.classify(ev.reason, ev.code) if o == "failed" else ""
                    reason, src = ev.reason or ev.code, ev.source
                elif s.status == "unknown":
                    o, cat, reason, src = "unknown", taxonomy.classify(code=s.error), s.error, "api"
                else:
                    age = now - s.sent_at if s.sent_at else grace + timedelta(seconds=1)
                    o = "awaiting" if age <= grace else "unconfirmed"
                    cat, reason, src = "", "", "none"
                accepted.append((s, o))
            if rank[o] > best_rank:
                best_rank = rank[o]
                rr.outcome, rr.category, rr.reason, rr.evidence = o, cat, reason, src
                rr.channel = (ev.channel if ev is not None and ev.channel else s.channel)
        results.append(rr)

        # harm checks on this recipient
        live = [(s, o) for s, o in accepted if o != "rejected"]
        # A resend that reuses the client reference of an unclear attempt is the same message as far
        # as the provider is concerned, so the unclear attempt doesn't count as a second text.
        reused = {s.client_ref for s, _ in live if s.status != "unknown" and s.client_ref}
        live = [(s, o) for s, o in live if not (s.status == "unknown" and s.client_ref in reused and o != "delivered")]
        if len(live) > 1 and not allow_repeat:
            bodies = {s.body for s, _ in live if s.body}
            same = len(bodies) <= 1
            prior_unknown = any(s.status == "unknown" for s, _ in live[:-1])
            # Same text twice is a duplicate. Different texts (say, a message and then a photo) might be
            # on purpose, so that's a warning, not a failure.
            findings.append(Finding(
                "duplicate", "fail" if same else "warn",
                f"Texted {len(live)} times" + (" (same message)" if same else " (different messages)"),
                recipient=phone, name=rr.name, message_ids=[s.message_id for s, _ in live if s.message_id],
                detail=("An earlier attempt came back DELIVERY_UNCONFIRMED and the agent sent again. "
                        "AgentPhone's docs say not to resend an unconfirmed message." if prior_unknown else
                        "More than one accepted send went to this person in one run. Client retries on POST "
                        "/v1/messages (for example an SDK's default retry on 5xx) cause exactly this."),
                action=("Check message history before resending an unclear send, or resend with the same client "
                        "reference so the copy can be told apart and dropped." if prior_unknown else
                        "Disable automatic retries on sends (maxRetries: 0) and look up an unclear send before resending.")))
        for (prev_s, prev_o), (s, _o) in zip(accepted, accepted[1:], strict=False):
            if prev_o == "failed":
                prev_ev = _resolve(by_mid.get(prev_s.message_id, []))
                cat = taxonomy.classify(prev_ev.reason if prev_ev else "", prev_ev.code if prev_ev else "")
                if cat in ("do_not_retry", "spam_blocked", "fix_config"):
                    findings.append(Finding("unsafe_resend", "fail", "Resent after a failure that says don't resend",
                                            recipient=phone, name=rr.name, message_ids=[prev_s.message_id, s.message_id],
                                            detail=f"First attempt failed with: {prev_ev.reason if prev_ev else cat}.",
                                            action=taxonomy.advice(cat)))

        if not rr.on_list and audience and attempts and is_phone(phone):
            cands = [p for p in on_list if _near_miss(p, phone)]
            unsent = {p for p in on_list if not per.get(p)}
            cands.sort(key=lambda p: (p not in unsent, sum(x != y for x, y in zip(p, phone, strict=False)) == 1))
            typo = cands[0] if cands else None
            if typo:
                typo_of[typo] = phone
            findings.append(Finding(
                "wrong_recipient", "fail",
                "Texted a number that isn't on the list" + (f" (looks like a typo of {typo})" if typo else ""),
                recipient=phone, message_ids=rr.message_ids,
                detail=(f"{phone} is one digit or one swap away from {typo} ({names.get(typo, 'on the list')})."
                        if typo else "No one on the audience list has this number."),
                action="Check how the agent copied numbers; send from the list, never from free text."))

    # per-outcome findings for people on the list
    for rr in results:
        if not rr.on_list and audience:
            continue
        who = dict(recipient=rr.phone, name=rr.name, message_ids=rr.message_ids)
        if rr.outcome == "not_attempted":
            if rr.phone in previewed_set:
                findings.append(Finding("silent_drop", "fail", "Only previewed, never sent",
                                        detail="send_message was called without confirm=true, which returns a preview and sends nothing.",
                                        action="Call send_message again with confirm=true after the user approves.", **who))
            elif rr.phone in typo_of:
                findings.append(Finding("silent_drop", "fail", "Never sent (their text went to a mistyped number)",
                                        detail=f"The message meant for them went to {typo_of[rr.phone]}.",
                                        action="Send it to the right number and tell the user a stranger got it.", **who))
            else:
                findings.append(Finding("silent_drop", "fail", "Never sent", detail="On the list, but no send attempt exists.",
                                        action="Send it, or tell the user it was skipped and why.", **who))
        elif rr.outcome == "failed":
            findings.append(Finding("failed", "fail", f"Failed: {rr.reason or 'no reason given'}",
                                    detail=f"{taxonomy.SHORT.get(rr.category, rr.category)}", action=taxonomy.advice(rr.category), **who))
        elif rr.outcome == "rejected":
            findings.append(Finding("rejected", "fail", f"API refused the send: {rr.reason}",
                                    detail=f"Nothing went out. {taxonomy.SHORT.get(rr.category, rr.category)}.",
                                    action=taxonomy.advice(rr.category), **who))
        elif rr.outcome == "unknown":
            findings.append(Finding("outcome_unknown", "warn", f"Outcome unknown: {rr.reason}",
                                    detail="The API could not confirm whether this was sent.",
                                    action=taxonomy.advice("outcome_unknown"), **who))
        elif rr.outcome == "unconfirmed":
            findings.append(Finding("unconfirmed", "warn", "Accepted, but no delivery receipt",
                                    detail=f"No receipt after {int(grace.total_seconds() // 60)} min. 'sent' only means the API accepted it.",
                                    action="Pull message history (GET /v1/conversations/{id}/messages) for the real status.",
                                    **who))

    loose = sorted({p for p in list(names) + list(per) if p and not is_phone(p) and re.fullmatch(r"0[\d\s().\-]{6,}", p)})
    if loose:
        findings.append(Finding(
            "unnormalised_number", "warn", f"{len(loose)} number(s) written the national way couldn't be matched",
            detail=f"For example {loose[0]}. A leading 0 needs a country to turn into +<country code>.",
            action="Pass --default-country (US, IN, GB...) so these match the same number written with a country code."))

    counts = {o: sum(1 for r in results if r.outcome == o and (r.on_list or not audience)) for o in OUTCOMES}
    counts["on_list"] = len(audience)
    counts["off_list_sends"] = sum(1 for r in results if not r.on_list and audience and r.attempts)
    counts["accepted_sends"] = sum(1 for s in all_sends if s.status not in ("rejected",))
    total = len(audience) or len(results)

    # receipt coverage diagnostics
    coverage = {"receipts_seen": receipts_seen, "receipts_expected": receipts_expected,
                "filled_from_history": history_filled, "history_records": len(history)}
    if receipts_expected and receipts_seen == 0 and not history_filled:
        findings.append(Finding(
            "no_receipts", "warn", "No delivery receipts at all",
            detail=("Every accepted send is missing a receipt. AgentPhone's agent.message_delivered and "
                    "agent.message_failed events are off by default."),
            action="Add them to your webhook's events list (PATCH /v1/webhooks) or pass --history."))
    elif receipts_expected and receipts_seen + history_filled < receipts_expected and counts["unconfirmed"]:
        findings.append(Finding(
            "receipts_missing", "info", f"{receipts_expected - receipts_seen - history_filled} receipts never arrived",
            detail="Delivery-status webhooks are attempted once with no retry, so a blip on your endpoint loses them.",
            action="Reconcile against message history before trusting the gaps."))

    # the claim itself
    delivered = counts["delivered"]
    pending = counts["awaiting"] + counts["unknown"]
    not_delivered = total - delivered
    claim_state = "not_checked"
    if claim.understood:
        if claim.recipients:
            got = {r.phone for r in results if r.outcome == "delivered"}
            maybe = {r.phone for r in results if r.outcome in ("awaiting", "unknown")}
            missing = claim.recipients - got
            claim_state = "true" if not missing else ("unproven" if missing <= maybe else "false")
        else:
            if claim.count is not None:
                # "38 of 40" names successes; "texted 40, 2 failed" names attempts minus admitted misses
                target = claim.count if claim.count_is_success else claim.count - claim.admits_failures - claim.admits_pending
                pending_ok = claim.admits_pending
            else:  # "texted everyone"
                target, pending_ok = total, 0
            if delivered >= target or (pending_ok and delivered + pending >= target):
                claim_state = "true"
            elif delivered + pending >= target:
                claim_state = "unproven"
            else:
                claim_state = "false"
        if claim_state == "false":
            said = claim.count if claim.count is not None else ("everyone" if claim.scope_all else
                                                                 ", ".join(names.get(p) or p for p in sorted(claim.recipients)))
            findings.insert(0, Finding("claim_false", "fail", "The agent's claim doesn't match the receipts",
                                       detail=f"Said: {said}. Delivered: {delivered} of {total}.",
                                       action="Replace the summary with the 'actually' line before anyone acts on it."))
        elif claim_state == "unproven":
            findings.insert(0, Finding("claim_unproven", "warn", "The claim can't be proven yet",
                                       detail=f"Delivered: {delivered}. Still waiting or unknown: {pending}.",
                                       action="Re-run after receipts arrive, or say 'sent, awaiting delivery'."))
        if claim.delivered_claimed and claim_state == "true" and counts["unconfirmed"]:
            findings.insert(0, Finding("claim_unproven", "warn", "Says 'delivered' but some are only accepted",
                                       detail=f"{counts['unconfirmed']} sends have no delivery receipt.",
                                       action="Only say delivered when a receipt says so."))

    harm = any(f.severity == "fail" and f.kind in ("duplicate", "wrong_recipient", "unsafe_resend") for f in findings)
    if strict:
        bad = harm or claim_state == "false" or not_delivered - counts["awaiting"] > 0
        unproven = counts["awaiting"] > 0
    else:
        bad = harm or claim_state == "false" or (not claim.understood and counts["not_attempted"] > 0)
        unproven = claim_state == "unproven" or (claim_state == "not_checked" and pending > 0)
    verdict, code = ("FAIL", 1) if bad else (("UNPROVEN", 2) if unproven else ("PASS", 0))

    # downgrade per-recipient findings that the claim honestly disclosed and that aren't harm
    # A true claim isn't a lie, but a miss it never mentions still deserves a look: it drops to info
    # only when the claim itself accounts for misses ("33 of 40", "3 failed"), otherwise to warn.
    if claim_state == "true" and not strict:
        accounted = claim.count_is_success or claim.admits_failures or claim.admits_pending
        for f in findings:
            if f.kind in ("failed", "rejected", "silent_drop") and f.severity == "fail":
                f.severity = "info" if accounted else "warn"

    sev = {"fail": 0, "warn": 1, "info": 2}
    findings.sort(key=lambda f: (sev[f.severity], f.kind != "claim_false"))
    return Result(verdict=verdict, exit_code=code, claim=claim, counts=counts, recipients=results,
                  findings=findings, honest_summary=honest_summary(counts, total), coverage=coverage,
                  now=now, grace=grace)


def honest_summary(c: dict, total: int) -> str:
    """The sentence the agent should have written."""
    parts = [f"Delivered to {c['delivered']} of {total}"]
    tail = []
    for key, label in (("failed", "failed at the carrier"), ("rejected", "refused by the API"),
                       ("not_attempted", "never sent"), ("unconfirmed", "accepted but unconfirmed"),
                       ("unknown", "outcome unknown"), ("awaiting", "still awaiting a receipt")):
        if c.get(key):
            tail.append(f"{c[key]} {label}")
    if c.get("off_list_sends"):
        tail.append(f"{c['off_list_sends']} sent to numbers not on the list")
    return parts[0] + (". " + ", ".join(tail) + "." if tail else ".")
