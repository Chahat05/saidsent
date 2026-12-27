# Claude Code

1. `pip install -e ".[mcp]"` from a clone of this repo.
2. Copy `settings.example.json` into `.claude/settings.json` (or merge the `Stop` block).
3. Copy `.saidsent.example.json` to your project root as `.saidsent.json`.
   - `audience`: who the agent is supposed to message (optional; without it saidsent checks the claim against the distinct recipients it can see).
   - `events`: where delivery receipts land. `saidsent listen --out events.jsonl` writes them there from AgentPhone's signed webhooks.
   - `sends`: leave null. The hook reads `send_message` calls and their results straight from the session transcript, and counts calls without `confirm=true` as previews, not sends.
4. Optional: give the agent a way to check itself before it reports back:

```
claude mcp add saidsent -- saidsent-mcp
```

The hook blocks a stop at most once per turn, only when the summary is false or someone was texted twice or by mistake. It never resends anything, and a hook error never blocks.
