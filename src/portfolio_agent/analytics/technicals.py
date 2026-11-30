"""Price-based indicators computed from daily bars. Pure functions: input a close/volume series."""

from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd

TRADING_DAYS = 252


def sma(close: pd.Series, window: int) -> float | None:
    return float(close.iloc[-window:].mean()) if len(close) >= window else None


def rsi(close: pd.Series, period: int = 14) -> float | None:
    """Wilder's RSI. Returns None when there is too little history."""
    if len(close) <= period:
        return None
    delta = close.diff().dropna()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    g, lo = float(gain.iloc[-1]), float(loss.iloc[-1])
    if lo == 0:
        return 100.0 if g > 0 else 50.0
    return 100 - 100 / (1 + g / lo)


def period_return(close: pd.Series, days: int) -> float | None:
    """Return over the last `days` calendar days (uses the last close on or before the start)."""
    if close.empty:
        return None
    start = close.index[-1] - pd.Timedelta(days=days)
    past = close[close.index <= start]
    if past.empty:
        return None
    return float(close.iloc[-1] / past.iloc[-1] - 1)


def ytd_return(close: pd.Series) -> float | None:
    if close.empty:
        return None
    prev_year_end = close[close.index < pd.Timestamp(close.index[-1].year, 1, 1)]
    return None if prev_year_end.empty else float(close.iloc[-1] / prev_year_end.iloc[-1] - 1)


@dataclass
class Technicals:
    last_close: float
    change_1d: float | None
    sma20: float | None
    sma50: float | None
    sma200: float | None
    rsi14: float | None
    high_52w: float | None
    low_52w: float | None
    pct_from_52w_high: float | None
    pct_from_52w_low: float | None
    volume_vs_20d: float | None
    volatility_ann: float | None
    ret_1m: float | None
    ret_3m: float | None
    ret_6m: float | None
    ret_ytd: float | None
    ret_1y: float | None
    trend: str  # plain-language summary of where price sits vs its moving averages


def compute_technicals(bars: pd.DataFrame) -> Technicals:
    close = bars["close"].dropna()
    vol = bars["volume"].dropna() if "volume" in bars else pd.Series(dtype=float)
    last = float(close.iloc[-1])
    year = close[close.index > close.index[-1] - pd.Timedelta(days=365)]
    hi, lo = (float(year.max()), float(year.min())) if len(year) >= 200 else (None, None)
    s20, s50, s200 = sma(close, 20), sma(close, 50), sma(close, 200)

    vol_ratio = None
    if len(vol) >= 21 and vol.iloc[-21:-1].mean() > 0:
        vol_ratio = float(vol.iloc[-1] / vol.iloc[-21:-1].mean())

    rets = close.pct_change().dropna()
    vol_ann = float(rets.iloc[-TRADING_DAYS:].std() * math.sqrt(TRADING_DAYS)) if len(rets) >= 20 else None

    if s50 is None:
        trend = "insufficient history"
    elif s200 is None:
        trend = "above 50-day average" if last > s50 else "below 50-day average"
    elif last > s50 > s200:
        trend = "uptrend (price > 50d > 200d)"
    elif last < s50 < s200:
        trend = "downtrend (price < 50d < 200d)"
    else:
        trend = "mixed (" + ("above" if last > s200 else "below") + " 200d, " + \
                ("above" if last > s50 else "below") + " 50d)"

    return Technicals(
        last_close=last,
        change_1d=float(close.iloc[-1] / close.iloc[-2] - 1) if len(close) > 1 else None,
        sma20=s20, sma50=s50, sma200=s200, rsi14=rsi(close),
        high_52w=hi, low_52w=lo,
        pct_from_52w_high=(last / hi - 1) if hi else None,
        pct_from_52w_low=(last / lo - 1) if lo else None,
        volume_vs_20d=vol_ratio, volatility_ann=vol_ann,
        ret_1m=period_return(close, 30), ret_3m=period_return(close, 91), ret_6m=period_return(close, 182),
        ret_ytd=ytd_return(close), ret_1y=period_return(close, 365), trend=trend,
    )
