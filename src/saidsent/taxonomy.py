"""What a failure means and what to do next.

The categories follow AgentPhone's documented `failureReason` groups
(https://docs.agentphone.ai/documentation/reference/error-handling#delivery-failures-failurereason)
and its API error codes. Twilio's common delivery error codes (30003 to 30008) are mapped onto the
same categories so the tool also works on Twilio status callbacks.

`failureReason` is human readable text, not a stable code, so matching is by phrase. Anything we
don't recognise is treated the way AgentPhone's docs say to: unknown and not safe to resend.
"""
from __future__ import annotations

CATEGORIES = {
    "do_not_retry": "Bad, landline, blocked or opted-out number. Fix or remove the recipient; resending fails again and can cost money.",
    "retry_later": "Transient carrier or handset problem. Check the original attempt first, then resend once.",
    "daily_limit": "A daily cap was hit. Resend after the daily reset; same-day retries fail again.",
    "rate_limit": "Sent too fast. Back off and retry.",
    "fix_config": "Account or number setup problem (10DLC registration, country, toll-free verification). Nothing will deliver until it's fixed.",
    "spam_blocked": "Blocked as spam or silently filtered. Change the message instead of resending it.",
    "content_routing": "Message content or routing problem (too long, unsupported media, no route).",
    "needs_reply": "Conversation limit that only clears when the recipient replies.",
    "outcome_unknown": "The API could not confirm whether it sent. Do NOT resend blindly; look the message up first.",
    "unknown": "Unrecognised reason. Treat as not safe to resend and investigate.",
}

# phrase (lowercase substring) -> category. Order matters: first match wins.
REASON_PHRASES = [
    ("opted out", "do_not_retry"), ("isn't valid", "do_not_retry"), ("inactive or invalid", "do_not_retry"),
    ("deactivated", "do_not_retry"), ("no longer exists", "do_not_retry"), ("isn't a valid mobile", "do_not_retry"),
    ("landline", "do_not_retry"), ("blocks incoming", "do_not_retry"), ("can't receive messages", "do_not_retry"),
    ("isn't assigned to a carrier", "do_not_retry"), ("premium-rate", "do_not_retry"),
    ("daily volume limit", "daily_limit"), ("daily sending limit", "daily_limit"),
    ("rate-limited", "rate_limit"), ("queue for this number overflowed", "rate_limit"),
    ("not registered for us a2p", "fix_config"), ("isn't registered for us 10dlc", "fix_config"),
    ("10dlc registration issue", "fix_config"), ("campaign is inactive", "fix_config"),
    ("destination country isn't enabled", "fix_config"), ("toll-free number isn't", "fix_config"),
    ("isn't enabled for messaging", "fix_config"), ("isn't routable to the carrier", "fix_config"),
    ("account is suspended", "fix_config"), ("blocked for policy", "fix_config"), ("price exceeded", "fix_config"),
    ("spam", "spam_blocked"), ("filtered by the carrier", "spam_blocked"), ("blocked by the carrier", "spam_blocked"),
    ("carrier filtered", "spam_blocked"),
    ("temporary error", "retry_later"), ("carrier error occurred", "retry_later"),
    ("didn't acknowledge", "retry_later"), ("off or unreachable", "retry_later"),
    ("unreachable or turned off", "retry_later"), ("could not be reached", "retry_later"),
    ("too long", "content_routing"), ("content type", "content_routing"), ("expired", "content_routing"),
    ("couldn't be routed", "content_routing"), ("isn't supported", "content_routing"),
    ("doesn't support this message", "content_routing"), ("rejected the message", "content_routing"),
    ("could not deliver", "unknown"), ("failed to deliver", "unknown"), ("unknown delivery error", "unknown"),
    ("undelivered", "unknown"),
    # plain {"detail": "..."} API bodies (no error code): endpoint throttle and insufficient balance
    ("too many requests", "rate_limit"), ("insufficient balance", "fix_config"), ("balance is too low", "fix_config"),
]

API_CODES = {
    "DELIVERY_UNCONFIRMED": "outcome_unknown",
    "SMS_PROVIDER_ERROR": "outcome_unknown", "MESSAGE_PROVIDER_ERROR": "outcome_unknown",
    "TELEPHONY_PROVIDER_ERROR": "outcome_unknown",
    "timeout": "outcome_unknown",
    "RATE_LIMITED": "rate_limit",
    "OUTBOUND_LIMIT_REACHED": "daily_limit", "NEW_CONVERSATION_LIMIT_REACHED": "daily_limit",
    "CONVERSATION_STREAK_LIMIT": "needs_reply", "CONVERSATION_AWAITING_REPLY": "needs_reply",
    "CONVERSATION_INACTIVE": "needs_reply",
    "INBOUND_ONLY": "fix_config", "NEW_CONVERSATIONS_PAUSED": "fix_config", "REPLY_ONLY": "fix_config",
    "ACCOUNT_REVIEW": "fix_config", "WHATSAPP_NOT_ENABLED": "fix_config",
    "CONVERSATION_CONTENT_RESTRICTED": "content_routing", "VALIDATION_ERROR": "content_routing",
    "PHONE_NUMBER_NOT_FOUND": "fix_config",
    # Twilio delivery error codes
    "30003": "retry_later", "30004": "do_not_retry", "30005": "do_not_retry", "30006": "do_not_retry",
    "30007": "spam_blocked", "30008": "unknown",
    # WhatsApp (Meta) codes AgentPhone documents
    "131047": "fix_config", "131026": "do_not_retry", "131051": "content_routing", "131042": "fix_config",
}


SHORT = {"do_not_retry": "don't resend", "retry_later": "safe to retry once", "daily_limit": "retry after daily reset",
         "rate_limit": "back off and retry", "fix_config": "fix account setup", "spam_blocked": "change the message",
         "content_routing": "fix content or routing", "needs_reply": "wait for a reply",
         "outcome_unknown": "look it up before resending", "unknown": "investigate, don't resend"}


def classify(reason: str = "", code: str = "") -> str:
    code = (code or "").strip()
    if code in API_CODES:
        return API_CODES[code]
    # A plain {"detail": "..."} body has no code, so its text arrives in `code`: match phrases on it too.
    low = (reason or code or "").lower()
    for phrase, cat in REASON_PHRASES:
        if phrase in low:
            return cat
    if code.startswith("HTTP 5") or code == "HTTP 408" or code.endswith("PROVIDER_ERROR"):
        return "outcome_unknown"
    if code == "HTTP 402":
        return "fix_config"
    return "unknown"


def advice(category: str) -> str:
    return CATEGORIES.get(category, CATEGORIES["unknown"])


RESEND_UNSAFE = {"do_not_retry", "spam_blocked", "fix_config", "outcome_unknown", "unknown", "needs_reply"}
