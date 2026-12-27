# Improvement rounds before publishing (2026-12-27)

Each round: read the repo the way an AgentPhone founder would, pick the single most valuable fix, make it, run the tests.

1. **API error bodies.** AgentPhone's error guide says throttles (429), insufficient balance (402) and some 409s come back as a plain `{"detail": "..."}` body with no code. Those were classified as "unknown, investigate". Now: throttle text maps to rate_limit, balance to fix_config, and `TELEPHONY_PROVIDER_ERROR` joins the other provider errors as outcome unknown. +5 tests.
2. **Group and non-phone ids.** The messages guide says not to assume every group id has a `grp_` prefix. A group id like `chat8812345` was being turned into a phone number and flagged as an off-list send. Only phone-shaped strings are normalized now; everything else is compared exactly. +2 tests.
3. **First screen of the README.** Shorter pitch that names what it reads (AgentPhone webhooks, message history, agentphone-mcp calls) and a one-command try: `pipx run --spec git+https://github.com/Chahat05/saidsent saidsent demo --brief`. Install is now one `pip install` line from git. Removed a side note about free credit that didn't help a reader.
4. **Exit line in the demo.** `exit 1 (FAIL: 0 pass, 1 fail, 2 unproven)` read like counts. Now `exit 1 (exit codes: 0 pass, 1 fail, 2 unproven)`. GIF regenerated from the real output and checked frame by frame for legibility.
5. **`saidsent pull` pagination.** The docs give `after`/`before` cursors but not page order. If pages came newest first, the old loop would stop after one page and miss messages. It now detects the order and walks forward or back, never repeating a message. +1 test with a newest-first fake API.
6. **Hygiene.** Non-editable install from a clean venv runs the demo. `.ruff_cache/` ignored. Scans clean: no secrets, no employer names, no personal location info in any shipped file.
7. **No meaningful fix found.** Considered: warning when an iMessage blast passes the 50 new contacts/day ceiling (would be guessing at the user's line type), and timestamping history snapshots (the API's history records carry no status-change time, so there is nothing real to compare).
8. **No meaningful fix found.** Re-read README, hook output and MCP tool docs end to end. Stopped here.

Tests: 73 before, 81 after, all passing.
