"""Provider-neutral market data types and interfaces.

Every object carries `source`, `fetched_at` and (via its data) `as_of`, so reports can cite
where each number came from and how fresh it is. Any provider can be added (Finnhub, Alpha
Vantage, Twelve Data) by implementing `MarketDataProvider`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import pandas as pd


class DataUnavailable(Exception):
    """The provider has no data for this request (unknown symbol, empty history, network error)."""


@dataclass
class PriceHistory:
    symbol: str
    currency: str | None
    source: str
    fetched_at: datetime
    bars: pd.DataFrame  # index: tz-naive daily DatetimeIndex; columns: open, high, low, close, volume
    stale: bool = False  # served from cache after a failed refresh

    @property
    def as_of(self) -> datetime | None:
        if self.bars.empty:
            return None
        ts = self.bars.index[-1]
        return datetime(ts.year, ts.month, ts.day, tzinfo=UTC)

    @property
    def last_close(self) -> float | None:
        return None if self.bars.empty else float(self.bars["close"].iloc[-1])


@dataclass
class Profile:
    symbol: str
    source: str
    fetched_at: datetime
    name: str | None = None
    quote_type: str | None = None  # EQUITY, ETF, ...
    sector: str | None = None
    industry: str | None = None
    country: str | None = None
    currency: str | None = None
    exchange: str | None = None
    category: str | None = None  # ETF category, when the provider gives one
    fundamentals: dict[str, Any] = field(default_factory=dict)
    stale: bool = False


@dataclass
class Financials:
    """Reported financial statements (annual and quarterly) plus analyst estimate trends.

    `annual` / `quarterly`: metric name → {period end (YYYY-MM-DD): value}. Values are in the
    company's reporting currency. Estimates are analyst opinions and are labelled as such downstream.
    """

    symbol: str
    source: str
    fetched_at: datetime
    currency: str | None = None
    annual: dict[str, dict[str, float]] = field(default_factory=dict)
    quarterly: dict[str, dict[str, float]] = field(default_factory=dict)
    estimates: dict[str, Any] = field(default_factory=dict)
    stale: bool = False


class MarketDataProvider(Protocol):
    name: str

    def history(self, symbol: str, days: int) -> PriceHistory:
        """Daily OHLCV for roughly the last `days` calendar days, split and dividend adjusted."""
        ...

    def profile(self, symbol: str) -> Profile:
        """Descriptive data and fundamentals snapshot."""
        ...


def now_utc() -> datetime:
    return datetime.now(UTC)
