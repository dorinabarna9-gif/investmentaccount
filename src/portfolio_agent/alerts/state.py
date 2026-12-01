"""Remember which drops were already reported, so a stock sitting low isn't re-announced every morning.

An alert repeats only after `quiet_days`, or sooner if the stock has fallen a further `worsen` (5 points) since
it was reported. Anything suppressed is still listed as "still open", so nothing quietly disappears.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from portfolio_agent.alerts.drop import DropEvent
from portfolio_agent.cache.store import Store


def _depth(e: DropEvent) -> float:
    return min(x for x in (e.move_1d, e.move_5d, e.from_20d_high) if x is not None)


def split_new(store: Store, events: list[DropEvent], now: datetime, quiet_days: int = 5,
              worsen: float = 0.05) -> tuple[list[DropEvent], list[tuple[DropEvent, datetime]]]:
    """(events to announce, events already announced earlier with the date)."""
    fresh, seen = [], []
    for e in events:
        hit = store.get(f"alert|{e.ticker}")
        if hit:
            at, payload = hit
            prev = json.loads(payload)["depth"]
            if now - at < timedelta(days=quiet_days) and _depth(e) > prev - worsen:
                seen.append((e, at))
                continue
        fresh.append(e)
    return fresh, seen


def record(store: Store, events: list[DropEvent], now: datetime) -> None:
    for e in events:
        store.put(f"alert|{e.ticker}", "alerts", "drop", e.ticker, now, json.dumps({"depth": _depth(e)}))
