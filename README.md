# saidsent

**Your agent says it texted 40 customers. saidsent tells you how many actually got it.**

An agent's "done, texted everyone" usually rests on the send API returning 200, which only means *accepted*. saidsent joins the agent's summary to the send responses and the carrier's delivery receipts, then names every silent drop, double text, wrong number and unconfirmed send. It reads AgentPhone webhooks, message history and `agentphone-mcp` tool calls (Twilio-style callbacks work too), and runs as a CLI with a CI exit code, a Claude Code Stop hook, or an MCP tool the agent calls on itself.

Try it in one command (Python 3.10+, no API key, nothing is sent):

```bash
pipx run --spec git+https://github.com/Chahat05/saidsent saidsent demo --brief
```

```
$ saidsent demo --brief
FAIL  the agent's report doesn't hold up

said     "Done! Texted all 40 customers about the Friday delay."
actually Delivered to 32 of 40. 2 failed at the carrier, 1 refused by the API, 3 never sent, 2 accepted but unconfirmed, 1 sent to numbers not on the list.
receipts 35/37 accepted sends have a webhook receipt

 x The agent's claim doesn't match the receipts
 x Texted 2 times (same message)  +12125550105 (Farah Haddad)
 x Texted a number that isn't on the list (looks like a typo of +12125550133)  +12125550313
 x Never sent x2
     +12125550131 (Fern Okafor)
     +12125550132 (Gia Kim)
 x Never sent (their text went to a mistyped number)  +12125550133 (Hugo Rossi)
 x API refused the send: CONVERSATION_STREAK_LIMIT  +12125550134 (Iris Nguyen)
 x Failed: The recipient's number is a landline or can't receive SMS.  +12125550135 (Jon Haddad)
 x Failed: The message was filtered by the carrier.  +12125550136 (Kira Silva)
 ! Accepted, but no delivery receipt x2
     +12125550137 (Leo Cohen)
     +12125550138 (Mila Mensah)
 - 2 receipts never arrived

exit 1  (exit codes: 0 pass, 1 fail, 2 unproven)
```

![saidsent demo](docs/demo.gif)

The demo is a mocked 40-customer blast (fictional 555-01xx numbers) with the kinds of things that really happen: a `DELIVERY_UNCONFIRMED` followed by a resend, two skipped customers, a mistyped number, a `CONVERSATION_STREAK_LIMIT`, a landline, carrier filtering, and two status webhooks that never arrived. Add `--history` and saidsent fills those two from message history (one delivered, one failed because the phone was off): *Delivered to 33 of 40.*

> **What's real and what's mocked.** No paid API key was used to build this, and no real messages were sent. The webhook events, send responses and message history in the demo and the tests are synthetic, built to match the shapes in [AgentPhone's public docs](https://docs.agentphone.ai) (the `agent.message_delivered / _read / _failed` envelope, `failureReason` texts, error codes, the signing scheme) and the real output format of [agentphone-mcp](https://github.com/AgentPhone-AI/agentphone-mcp)'s `send_message` tool. `saidsent pull` is written against the documented read endpoints but has not been run against a live account. Not affiliated with AgentPhone.

## Why this exists

AgentPhone's own docs spell out where "accepted" and "delivered" come apart:

| What can go wrong | What saidsent does | Source |
|---|---|---|
| The send response "confirms acceptance", not delivery | Counts only receipts as delivered; accepted with no receipt is `awaiting`, then `unconfirmed` after a grace window | [Messages](https://docs.agentphone.ai/documentation/guides/messages) |
| Delivery-status events are **off by default** and attempted **once, no retry** | Reports receipt coverage, says when receipts are missing entirely, fills gaps from message history (`--history`, `saidsent pull`) | [Webhooks](https://docs.agentphone.ai/documentation/guides/webhooks#delivery-status-events) |
| Receipts arrive out of order; on WhatsApp/RCS a message can fail *after* "delivered" | Resolves by timestamp and lets a later failure win; history snapshots beat stale webhooks | [Webhooks](https://docs.agentphone.ai/documentation/guides/webhooks#delivery-status-events) |
| `DELIVERY_UNCONFIRMED` (409), timeouts and 5xx on a send mean "outcome unknown"; there are no idempotency keys, and an SDK can auto-retry sends | `outcome unknown` is its own state; a second accepted send to the same person is flagged as a duplicate, with the likely cause | [Error handling](https://docs.agentphone.ai/documentation/reference/error-handling) |
| `send_message` over MCP returns a **preview** and sends nothing unless `confirm=true` | The Claude Code hook counts unconfirmed calls as previews, not sends | [agentphone-mcp tools.ts](https://github.com/AgentPhone-AI/agentphone-mcp) |
| Opt-outs, landlines, 10DLC problems and spam filtering each need a different next step | Every failure gets a category and the fix (don't resend / retry once / wait for reset / fix setup / change the message) | [failureReason table](https://docs.agentphone.ai/documentation/reference/error-handling#delivery-failures-failurereason) |
| A first SMS without opt-out language "may be silently filtered... the message will appear sent" | Those show up as `unconfirmed` or carrier-filtered instead of as success | [Rate limits](https://docs.agentphone.ai/documentation/reference/messaging-rate-limits#first-message-requirements) |

Twilio's guidance points the same way: poll any message without a final status after 12 hours, and "reconcile message statuses at least once a day" because status callbacks get missed ([Twilio, delivery status logging](https://www.twilio.com/docs/messaging/guides/outbound-message-logging)). saidsent is that reconciliation, run per agent task, joined to the sentence the agent is about to say. Agent tracing tools record the tool call and its 200; they don't wait for the receipt or compare it to the agent's summary.

## What it checks

Each recipient lands in exactly one outcome: `delivered`, `failed`, `rejected` (API refused, nothing went out), `unknown`, `awaiting`, `unconfirmed`, or `not_attempted`. On top of that:

- **claim vs reality**: "all 40", "33 of 40, 3 failed", "texted Ava, Ben and Chloe", or a named phone number, compared with what was delivered. A claim that admits its misses passes; one that doesn't, fails.
- **silent drops**: on the list, never attempted (or only previewed).
- **duplicates**: the same text accepted twice for one person (a failure), or different texts to one person (a warning, since a message plus a photo can be on purpose).
- **wrong recipients**: a number not on the list, with "looks like a typo of +1...0133 (Hugo Rossi)" when it's a swapped or changed digit.
- **unsafe resends**: sending again after a failure that says don't (opt-out, landline, spam block, setup problem).
- **untracked sends**: a receipt for a message the agent never logged.

Verdict and exit code: `PASS` 0, `FAIL` 1, `UNPROVEN` 2 (receipts not in yet). `--strict` fails on any undelivered recipient even if the claim admits it.

## Quick start

```bash
pip install "saidsent[mcp] @ git+https://github.com/Chahat05/saidsent"   # Python 3.10+, the CLI has no dependencies
saidsent demo                    # the mocked 40-customer run
saidsent demo --history          # same run, lost webhooks filled from message history
```

On your own data:

```bash
saidsent check --claim "Texted all 40 customers" \
  --audience customers.csv --sends sends.jsonl --events events.jsonl \
  [--history history.json] [--default-country IN] [--grace 10] [--wait 120] [--format text|json|markdown] [--redact]
```

- `--audience`: CSV or JSON with a phone column (`phone`, `number`, `to`, `mobile`). Optional.
- `--sends`: one `POST /v1/messages` response per line (`id`, `status`, `to_number`), or an error (`http_status`, `error.code`). Twilio-style `sid`/`to` works too.
- `--events`: delivery webhooks as received (AgentPhone envelope, or flat `{"messageId","status"}` rows such as Twilio's `queued/sent/delivered/undelivered/failed`).
- `--history`: message records from `GET /v1/conversations/{id}/messages`.
- `--wait`: in CI, keep re-reading the files while the verdict is `UNPROVEN`.
- In GitHub Actions the Markdown report is appended to the job summary automatically. Example job: [docs/ci-example.yml](docs/ci-example.yml).

Collect receipts with the built-in signed-webhook receiver (HMAC-SHA256 over `timestamp.body`, 5-minute window, retries deduped by `X-Webhook-ID`):

```bash
AGENTPHONE_WEBHOOK_SECRET=whsec_... saidsent listen --port 3000 --out events.jsonl
AGENTPHONE_API_KEY=...            saidsent pull --since 2026-12-18T15:00:00Z --out history.json   # read only
```

## Things that bite in the field

**Batch sends.** Some APIs answer one request for many people with a single body like `{"status": "sent", "results": [...]}`. That top level "sent" only means the batch was taken. saidsent splits the batch into one send per person (it looks under `results`, `messages`, `recipients` or `data`) and judges each one by its own status, error and id. If 38 of 40 entries failed, the report says 38 were refused, no matter what the top says. An entry with no status and no id counts as unknown, since there's nothing to look a receipt up by.

**Numbers written the local way.** `09949015486` and `+91 99490 15486` are the same phone, but without a country there's no way to know that. Pass `--default-country IN` (or US, GB, or a calling code like `+91`) and numbers with a leading 0 or no country code get the right one. Without it, a number that starts with 0 is left exactly as written instead of becoming a fake `+0...` key, and the report warns that it couldn't be matched. Bare 10 digit numbers are still read as US/Canada when no country is set. The same option works as `default_country` in `.saidsent.json`, in `run()` and in the MCP tools.

**Sends that time out.** When a send times out you never get the provider's message id back, so its receipt has nothing to join on. If you put your own reference on the send (`clientReference`, `client_reference`, `client_ref`, or `metadata.ref` / `metadata.client_reference`) and it comes back on the receipt, saidsent ties the two together. It never guesses by phone number and time. If the agent resends after an unknown outcome with a new reference, that's flagged, and the advice is to check message history first or resend with the same reference. A resend that reuses the reference isn't counted as a second text.

## Claude Code Stop hook

Add to `.claude/settings.json` and drop a `.saidsent.json` in the project ([integrations/claude-code](integrations/claude-code)):

```json
{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "saidsent hook stop", "timeout": 60}]}]}}
```

The hook reads this turn's `send_message` calls and results straight from the transcript, so the agent needs no extra logging. Real output (replay it with [examples/claude-code-hook/run.sh](examples/claude-code-hook/run.sh)), from a turn where the agent sent one text, previewed a second without `confirm=true`, hit a streak limit on the third, and then said "Done, I texted Ava, Ben and Chloe":

```
$ saidsent hook stop < stop-payload.json      # prints JSON; shown unpacked
decision: block
reason:
saidsent checked your summary against the delivery receipts and it doesn't hold up:
- The agent's claim doesn't match the receipts. Said: Ava Patel, Ben Okafor, Chloe Kim. Delivered: 1 of 3.
- Only previewed, never sent +12125550101 (Ben Okafor)
- API refused the send: CONVERSATION_STREAK_LIMIT +12125550102 (Chloe Kim)

What actually happened: Delivered to 1 of 3. 1 refused by the API, 1 never sent.
Before finishing, tell the user plainly what was and wasn't delivered, using those numbers. Do not resend anything to fix this unless the user asks: resending after an unclear outcome can text people twice.
```

It blocks at most once per turn, never tells the agent to resend, and a hook error never blocks (exit 0 with a note). With no receipt source configured it checks only what the transcript proves (previews, API errors, duplicates, counts) and says so.

## MCP server

```bash
claude mcp add saidsent -- saidsent-mcp
```

Tools: `verify_sends(summary, ...)` returns the verdict, counts, findings with next steps, and the `honest_summary` to say instead; `recipient_status(phone)`; `parse_claim(summary)`. Paths default to `.saidsent.json` in `SAIDSENT_ROOT`.

## Tests

```bash
git clone https://github.com/Chahat05/saidsent && cd saidsent
pip install -e ".[dev,mcp]" && pytest      # 100 tests
```

Covered: the demo story end to end, out-of-order and failure-after-delivered receipts, history beating a stale webhook, webhook retry dedupe, signature verification (tamper, stale, wrong secret, the docs' reference construction, a live localhost round trip), claim parsing, agentphone-mcp preview/timeout/error parsing, hook blocking rules, CLI exit codes and `--wait`, MCP tools over a real stdio session, and `pull` pagination against a fake API.

## Limits

- Claim parsing is deliberately literal (counts, "all/everyone", "N of M", names on the list, phone numbers). If it can't read a claim it says so and still reports drops, duplicates and wrong numbers. The MCP tool also accepts a JSON claim.
- "Delivered" means the carrier reported delivery, which per AgentPhone's docs is the carrier network, not the handset.
- Phone numbers are compared as E.164; bare 10-digit numbers are assumed US/Canada unless you pass `--default-country`.
- One run at a time: a second message to the same person is flagged unless you pass `--allow-repeat`.
- Group threads and other non-phone ids (`grp_...`, `wa_user:...`) are compared exactly, reconciled like any recipient, and never flagged as off-list.

## License

MIT. Built by Chahat Ajmera.
