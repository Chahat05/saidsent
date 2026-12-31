"""One entry point shared by the CLI, the Claude Code hook and the MCP server."""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from . import claims as claims_mod
from .events import country_code, load_audience, load_events, load_history, load_sends, parse_ts
from .reconcile import Result, reconcile

CONFIG_NAME = ".saidsent.json"


def load_config(root: Path | None = None) -> dict:
    root = Path(root or Path.cwd())
    p = root / CONFIG_NAME
    if not p.exists():
        return {}
    cfg = json.loads(p.read_text())
    for k in ("audience", "sends", "events", "history"):
        if cfg.get(k) and not Path(cfg[k]).is_absolute():
            cfg[k] = str(root / cfg[k])
    return cfg


def _maybe(path):
    if not path:
        return None
    if not Path(path).exists():
        raise FileNotFoundError(f"no such file: {path}")
    return path


def run(claim: str, audience=None, sends=None, events=None, history=None, now=None,
        grace_minutes: float = 10, strict: bool = False, allow_repeat: bool = False,
        previewed: list[str] | None = None, default_country: str | None = None) -> Result:
    dc = default_country or None
    country_code(dc)  # fail early on a country we don't know
    return reconcile(
        audience=load_audience(_maybe(audience) if isinstance(audience, (str, Path)) else audience, dc),
        sends=load_sends(_maybe(sends) if isinstance(sends, (str, Path)) else sends, dc),
        events=load_events(_maybe(events) if isinstance(events, (str, Path)) else events, default_country=dc),
        history=load_history(_maybe(history) if isinstance(history, (str, Path)) else history, dc),
        claim=claims_mod.parse(claim or "", default_country=dc),
        now=parse_ts(now) if isinstance(now, str) else now,
        grace=timedelta(minutes=grace_minutes), strict=strict, allow_repeat=allow_repeat,
        previewed=previewed, default_country=dc)
