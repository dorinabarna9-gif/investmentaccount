"""SQLite cache in front of any MarketDataProvider.

* Respects rate limits: fresh entries (within the TTL) are served without a network call.
* If a refresh fails, the last cached copy is served with `stale=True`, so reports can say
  "stale" instead of guessing or failing.
* Every fetched daily bar is also appended to `price_bars`, a growing local price archive
  used later to backtest recommendations.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import TypeVar

import pandas as pd

from portfolio_agent.providers.base import DataUnavailable, Financials, MarketDataProvider, PriceHistory, Profile

T = TypeVar("T")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    kind TEXT NOT NULL,
    symbol TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS price_bars (
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    source TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL, volume REAL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (symbol, date, source)
);
"""


class Store:
    def __init__(self, path: str | Path = "data/agent.db"):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.executescript(_SCHEMA)

    def get(self, key: str) -> tuple[datetime, str] | None:
        row = self.conn.execute("SELECT fetched_at, payload FROM cache WHERE key = ?", (key,)).fetchone()
        return (datetime.fromisoformat(row[0]), row[1]) if row else None

    def put(self, key: str, provider: str, kind: str, symbol: str, fetched_at: datetime, payload: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO cache (key, provider, kind, symbol, fetched_at, payload) VALUES (?,?,?,?,?,?)",
            (key, provider, kind, symbol, fetched_at.isoformat(), payload),
        )
        self.conn.commit()

    def archive_bars(self, h: PriceHistory) -> None:
        rows = [
            (h.symbol, d.strftime("%Y-%m-%d"), h.source, *(None if pd.isna(v) else float(v) for v in r),
             h.fetched_at.isoformat())
            for d, r in zip(h.bars.index, h.bars[["open", "high", "low", "close", "volume"]].itertuples(index=False),
                            strict=True)
        ]
        self.conn.executemany("INSERT OR REPLACE INTO price_bars VALUES (?,?,?,?,?,?,?,?,?)", rows)
        self.conn.commit()


def _history_to_json(h: PriceHistory) -> str:
    return json.dumps({"symbol": h.symbol, "currency": h.currency, "source": h.source,
                       "fetched_at": h.fetched_at.isoformat(),
                       "bars": h.bars.to_json(orient="split", date_format="iso")})


def _history_from_json(s: str) -> PriceHistory:
    d = json.loads(s)
    bars = pd.read_json(StringIO(d["bars"]), orient="split")
    bars.index = pd.DatetimeIndex(pd.to_datetime(bars.index).tz_localize(None) if bars.index.tz is None
                                  else pd.to_datetime(bars.index).tz_convert(None))
    return PriceHistory(symbol=d["symbol"], currency=d["currency"], source=d["source"],
                        fetched_at=datetime.fromisoformat(d["fetched_at"]), bars=bars)


def _profile_to_json(p: Profile) -> str:
    d = asdict(p)
    d["fetched_at"] = p.fetched_at.isoformat()
    return json.dumps(d, default=str)


def _profile_from_json(s: str) -> Profile:
    d = json.loads(s)
    d["fetched_at"] = datetime.fromisoformat(d["fetched_at"])
    return Profile(**d)


def _financials_to_json(f: Financials) -> str:
    d = asdict(f)
    d["fetched_at"] = f.fetched_at.isoformat()
    return json.dumps(d, default=str)


def _financials_from_json(s: str) -> Financials:
    d = json.loads(s)
    d["fetched_at"] = datetime.fromisoformat(d["fetched_at"])
    return Financials(**d)


class CachedProvider:
    """Wraps a provider with TTL caching and stale fallback. It is a MarketDataProvider itself."""

    def __init__(self, inner: MarketDataProvider, store: Store, history_ttl: timedelta = timedelta(minutes=30),
                 profile_ttl: timedelta = timedelta(hours=24), refresh: bool = False):
        self.inner = inner
        self.store = store
        self.name = inner.name
        self.history_ttl = history_ttl
        self.profile_ttl = profile_ttl
        self.refresh = refresh

    def _cached(self, kind: str, symbol: str, params: str, ttl: timedelta,
                fetch: Callable[[], T], dump: Callable[[T], str], load: Callable[[str], T]) -> T:
        key = f"{self.inner.name}|{kind}|{symbol}|{params}"
        hit = self.store.get(key)
        now = datetime.now(UTC)
        if hit and not self.refresh and now - hit[0] < ttl:
            return load(hit[1])
        try:
            value = fetch()
        except DataUnavailable:
            if hit:  # serve last known copy, clearly marked as stale
                stale = load(hit[1])
                stale.stale = True  # type: ignore[attr-defined]
                return stale
            raise
        self.store.put(key, self.inner.name, kind, symbol, now, dump(value))
        return value

    def history(self, symbol: str, days: int) -> PriceHistory:
        def fetch() -> PriceHistory:
            h = self.inner.history(symbol, days)
            self.store.archive_bars(h)
            return h

        return self._cached("history", symbol, str(days), self.history_ttl, fetch, _history_to_json,
                            _history_from_json)

    def profile(self, symbol: str) -> Profile:
        return self._cached("profile", symbol, "", self.profile_ttl,
                            lambda: self.inner.profile(symbol), _profile_to_json, _profile_from_json)

    def financials(self, symbol: str) -> Financials:
        fetch = getattr(self.inner, "financials", None)
        if fetch is None:
            raise DataUnavailable(f"{self.inner.name} has no financial statements")
        return self._cached("financials", symbol, "", self.profile_ttl, lambda: fetch(symbol),
                            _financials_to_json, _financials_from_json)

    def screen(self, regions: list[str], min_market_cap: float, max_market_cap: float | None = None,
               size: int = 250) -> list[dict]:
        fetch = getattr(self.inner, "screen", None)
        if fetch is None:
            raise DataUnavailable(f"{self.inner.name} has no screener")
        params = f"{','.join(sorted(regions))}|{min_market_cap:g}|{max_market_cap or 0:g}|{size}"
        return self._cached("screen", "*", params, self.profile_ttl,
                            lambda: fetch(regions, min_market_cap, max_market_cap, size),
                            json.dumps, lambda raw: _Rows(json.loads(raw)))


class _Rows(list):
    """A cached list that can carry the `stale` mark like the other cached types."""

    stale = False
