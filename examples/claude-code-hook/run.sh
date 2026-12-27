#!/bin/sh
# Replays a Claude Code Stop event for transcript.jsonl (mocked agentphone-mcp tool calls).
cd "$(dirname "$0")"
printf '{"session_id":"demo","transcript_path":"%s/transcript.jsonl","cwd":"%s","hook_event_name":"Stop","stop_hook_active":false}' "$PWD" "$PWD" \
  | saidsent hook stop
