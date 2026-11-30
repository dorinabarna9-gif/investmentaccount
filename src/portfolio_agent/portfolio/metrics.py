"""Portfolio risk and performance maths.

Risk metrics use a *current-holdings* simulation: today's share counts priced over the lookback
window and converted to EUR daily. This is the standard way to describe the risk of the portfolio
as it stands now. It is not your realised track record; for that, see realised and unrealised P&L.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd

from portfolio_agent.analytics.technicals import TRADING_DAYS, period_return, ytd_return


def to_base_series(close_local: pd.Series, fx_quote_per_base: pd.Series | None) -> pd.Series:
    """Convert a local-currency price series to base currency using a daily FX series."""
    if fx_quote_per_base is None:
        return close_local
    fx = fx_quote_per_base.reindex(close_local.index.union(fx_quote_per_base.index)).ffill()
    return (close_local / fx.reindex(close_local.index)).dropna()


def holdings_value_series(quantities: Mapping[str, float], prices_base: Mapping[str, pd.Series]) -> pd.DataFrame:
    """Daily base-currency value per holding, aligned on a common calendar.

    Markets have different holidays, so prices are forward-filled across gaps. Rows before
    every holding has a first price are dropped.
    """
    frame = pd.DataFrame({t: prices_base[t] * float(q) for t, q in quantities.items() if t in prices_base})
    frame = frame.sort_index().ffill().dropna()
    return frame


def max_drawdown(values: pd.Series) -> float:
    peak = values.cummax()
    return float((values / peak - 1).min())


@dataclass
class RiskMetrics:
    start: pd.Timestamp
    end: pd.Timestamp
    observations: int
    volatility_ann: float
    max_drawdown: float
    sharpe: float | None
    beta: float | None
    correlation_to_benchmark: float | None
    risk_free_rate: float
    returns: dict[str, float | None]  # portfolio period returns (simulated, EUR)
    benchmark_returns: dict[str, float | None]


def _period_returns(series: pd.Series) -> dict[str, float | None]:
    return {"1M": period_return(series, 30), "3M": period_return(series, 91), "6M": period_return(series, 182),
            "YTD": ytd_return(series), "1Y": period_return(series, 365)}


def risk_metrics(portfolio_value: pd.Series, benchmark_base: pd.Series | None, risk_free_rate: float) -> RiskMetrics:
    pv = portfolio_value.dropna()
    rets = pv.pct_change().dropna()
    vol = float(rets.std() * math.sqrt(TRADING_DAYS))
    excess = rets.mean() * TRADING_DAYS - risk_free_rate
    sharpe = float(excess / vol) if vol > 0 else None

    beta = corr = None
    bench_rets: dict[str, float | None] = {}
    if benchmark_base is not None and not benchmark_base.empty:
        b = benchmark_base.reindex(pv.index.union(benchmark_base.index)).ffill().reindex(pv.index)
        br = b.pct_change()
        joined = pd.concat([rets, br], axis=1, keys=["p", "b"], sort=True).dropna()
        if len(joined) > 20 and joined["b"].var() > 0:
            beta = float(joined["p"].cov(joined["b"]) / joined["b"].var())
            corr = float(joined["p"].corr(joined["b"]))
        bench_rets = _period_returns(b.dropna())

    return RiskMetrics(
        start=pv.index[0], end=pv.index[-1], observations=len(rets), volatility_ann=vol,
        max_drawdown=max_drawdown(pv), sharpe=sharpe, beta=beta, correlation_to_benchmark=corr,
        risk_free_rate=risk_free_rate, returns=_period_returns(pv), benchmark_returns=bench_rets,
    )


def concentration(weights: Mapping[str, float]) -> dict[str, float]:
    w = np.array([v for v in weights.values() if v > 0])
    if w.size == 0:
        return {"hhi": 0.0, "effective_n": 0.0, "top1": 0.0, "top3": 0.0}
    w = w / w.sum()
    hhi = float((w**2).sum())
    s = np.sort(w)[::-1]
    return {"hhi": hhi, "effective_n": 1 / hhi, "top1": float(s[0]), "top3": float(s[:3].sum())}


def top_correlations(holding_values: pd.DataFrame, n: int = 5, min_obs: int = 60) -> list[tuple[str, str, float]]:
    rets = holding_values.pct_change().dropna()
    if len(rets) < min_obs or rets.shape[1] < 2:
        return []
    c = rets.corr()
    pairs = [(a, b, float(c.loc[a, b])) for i, a in enumerate(c.columns) for b in c.columns[i + 1:]]
    return sorted(pairs, key=lambda p: -p[2])[:n]


def group_weights(weights: Mapping[str, float], labels: Mapping[str, str]) -> dict[str, float]:
    out: dict[str, float] = {}
    for t, w in weights.items():
        k = labels.get(t) or "Unknown"
        out[k] = out.get(k, 0.0) + w
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))
