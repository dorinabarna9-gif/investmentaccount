"""Backtest the recommendations_log against the local price archive (`price_bars`).

For every logged recommendation whose horizon has fully elapsed, take the archived close on or before the
recommendation date and the first close on or after date + horizon, and compare with the benchmark over the
same dates. Prices are local-currency adjusted closes, so FX is not included. Recommendations logged before
symbols were recorded, or without enough archived prices, are counted as skipped, not guessed.

"Hit" means: Buy more → price rose; Trim/Sell → price fell. Hold has no direction, so only its average
return is shown. With a handful of recommendations these numbers are anecdotes, not evidence.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pandas as pd

from portfolio_agent.cache import Store


@dataclass
class Outcome:
    ticker: str
    action: str
    confidence: str
    date: str
    horizon_days: int
    ret: float
    bench_ret: float | None

    @property
    def excess(self) -> float | None:
        return None if self.bench_ret is None else self.ret - self.bench_ret

    @property
    def hit(self) -> bool | None:
        if self.action == "Buy more":
            return self.ret > 0
        if self.action in ("Trim", "Sell"):
            return self.ret < 0
        return None


@dataclass
class BacktestResult:
    outcomes: list[Outcome]
    skipped: dict[str, int]  # reason → count

    def summary(self) -> list[dict]:
        df = pd.DataFrame([{"action": o.action, "horizon": o.horizon_days, "ret": o.ret, "excess": o.excess,
                            "hit": o.hit} for o in self.outcomes])
        if df.empty:
            return []
        rows = []
        for (action, hz), g in df.groupby(["action", "horizon"]):
            hits = g["hit"].dropna()
            rows.append({"action": action, "horizon": int(hz), "n": len(g), "avg_return": float(g["ret"].mean()),
                         "avg_excess": None if g["excess"].isna().all() else float(g["excess"].mean()),
                         "hit_rate": float(hits.astype(bool).mean()) if len(hits) else None})
        return rows


def _closes(store: Store, symbol: str) -> pd.Series:
    rows = store.conn.execute(
        "SELECT date, close FROM price_bars WHERE symbol = ? AND close IS NOT NULL ORDER BY date, fetched_at",
        (symbol,)).fetchall()
    if not rows:
        return pd.Series(dtype=float)
    s = pd.Series([r[1] for r in rows], index=pd.to_datetime([r[0] for r in rows]))
    return s[~s.index.duplicated(keep="last")]


def _fwd(close: pd.Series, start: pd.Timestamp, end: pd.Timestamp) -> float | None:
    before, after = close[close.index <= start], close[close.index >= end]
    if before.empty or after.empty or before.index[-1] < start - pd.Timedelta(days=5):
        return None
    if after.index[0] > end + pd.Timedelta(days=5):
        return None
    return float(after.iloc[0] / before.iloc[-1] - 1)


def backtest(store: Store, horizons: tuple[int, ...] = (5, 20, 60), benchmark: str = "^GSPC",
             now: datetime | None = None) -> BacktestResult:
    now = now or datetime.now(UTC)
    try:
        rows = store.conn.execute("SELECT generated_at, ticker, action, confidence, payload "
                                  "FROM recommendations_log ORDER BY id").fetchall()
    except sqlite3.OperationalError:  # table not created yet
        rows = []
    bench = _closes(store, benchmark)
    out: list[Outcome] = []
    skipped: dict[str, int] = {}
    seen: set[tuple[str, str]] = set()
    for ts, ticker, action, conf, payload in rows:
        if action not in ("Buy more", "Hold", "Trim", "Sell"):  # flagged/unreviewed rows carry no call
            continue
        when = datetime.fromisoformat(ts)
        if (ticker, when.date().isoformat()) in seen:  # one per ticker per day: repeated runs aren't new evidence
            continue
        seen.add((ticker, when.date().isoformat()))
        symbol = (json.loads(payload).get("facts") or {}).get("symbol")
        if not symbol:
            skipped["no symbol recorded"] = skipped.get("no symbol recorded", 0) + 1
            continue
        close = _closes(store, symbol)
        start = pd.Timestamp(when.date())
        for h in horizons:
            end = start + pd.Timedelta(days=h)
            if end.date() > (now - timedelta(days=1)).date():
                skipped["horizon not elapsed"] = skipped.get("horizon not elapsed", 0) + 1
                continue
            r = _fwd(close, start, end) if not close.empty else None
            if r is None:
                skipped["no archived prices"] = skipped.get("no archived prices", 0) + 1
                continue
            b = _fwd(bench, start, end) if not bench.empty else None
            out.append(Outcome(ticker, action, conf, start.date().isoformat(), h, r, b))
    return BacktestResult(out, skipped)
