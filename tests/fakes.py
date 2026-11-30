"""Deterministic offline market-data provider for tests."""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pandas as pd

from portfolio_agent.providers.base import DataUnavailable, PriceHistory, Profile

END = pd.Timestamp("2026-11-30")


def bdays(n: int, end: pd.Timestamp = END) -> pd.DatetimeIndex:
    return pd.bdate_range(end=end, periods=n)


def bars_from_close(close: pd.Series, volume: float = 1_000_000) -> pd.DataFrame:
    return pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
                         "volume": volume}, index=close.index)


def geometric(start: float, daily: float, n: int, end: pd.Timestamp = END) -> pd.Series:
    idx = bdays(n, end)
    return pd.Series(start * (1 + daily) ** np.arange(n), index=idx)


class FakeProvider:
    name = "fake"

    def __init__(self, series: dict[str, tuple[pd.Series, str]], profiles: dict[str, Profile] | None = None):
        self.series = series
        self.profiles = profiles or {}
        self.calls: list[tuple[str, str]] = []

    def history(self, symbol: str, days: int) -> PriceHistory:
        self.calls.append(("history", symbol))
        if symbol not in self.series:
            raise DataUnavailable(f"{symbol}: unknown")
        close, ccy = self.series[symbol]
        close = close[close.index > close.index[-1] - pd.Timedelta(days=days)]
        return PriceHistory(symbol=symbol, currency=ccy, source=self.name,
                            fetched_at=datetime(2026, 11, 30, 22, tzinfo=UTC), bars=bars_from_close(close))

    def profile(self, symbol: str) -> Profile:
        self.calls.append(("profile", symbol))
        if symbol not in self.profiles:
            raise DataUnavailable(f"{symbol}: no profile")
        return self.profiles[symbol]


def profile(symbol: str, **kw: object) -> Profile:
    return Profile(symbol=symbol, source="fake", fetched_at=datetime(2026, 11, 30, tzinfo=UTC), **kw)  # type: ignore[arg-type]
