"""Scheduled market events (config/events.yaml). Days listed under `skip` get no new entries.

Shared by the backtester and the live runner so both apply exactly the same calendar.
"""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path

import yaml

from tradingbot.config import BACKEND_DIR

EVENTS_FILE = BACKEND_DIR / "config" / "events.yaml"
LABELS = {"rbi_policy": "RBI policy day", "budget": "Union Budget day"}


@lru_cache(maxsize=4)
def _skip_days(path: Path = EVENTS_FILE) -> dict[date, str]:
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: dict[date, str] = {}
    for kind, days in (raw.get("skip") or {}).items():
        for d in days or []:
            out[d if isinstance(d, date) else date.fromisoformat(str(d))] = LABELS.get(kind, kind)
    return out


def skip_reason(day: date) -> str | None:
    """Why no new trades should open on `day`, or None for a normal day."""
    label = _skip_days().get(day)
    return f"{label}: sitting out (scheduled announcement whipsaws breakouts)" if label else None
