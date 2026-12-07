"""Historical stress test: what today's weights would have lost in past sell-offs.

This is a plausible-downside estimate, not a forecast. Each holding is replayed through the scenario with
its own EUR-converted prices. A holding that did not exist yet is proxied by the benchmark's move times the
portfolio's beta (clearly labelled); if even that is missing it is left out and the coverage is reported.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date

import pandas as pd


@dataclass(frozen=True)
class Scenario:
    name: str
    start: date
    end: date  # the market trough


SCENARIOS = (
    Scenario("COVID crash (Feb-Mar 2020)", date(2020, 2, 19), date(2020, 3, 23)),
    Scenario("2022 bear market (Jan-Oct 2022)", date(2022, 1, 3), date(2022, 10, 12)),
)


def window_return(series: pd.Series, start: date, end: date, max_gap_days: int = 7) -> float | None:
    """Return between the last price on/before `start` and the last price on/before `end`.

    None when the series doesn't cover the window (starts later than `start` + gap).
    """
    s = series.dropna()
    if s.empty:
        return None
    s0, s1 = pd.Timestamp(start), pd.Timestamp(end)
    if s.index[0] > s0 + pd.Timedelta(days=max_gap_days) or s.index[-1] < s1 - pd.Timedelta(days=max_gap_days):
        return None
    before = s[s.index <= s0]
    p0 = float(before.iloc[-1]) if not before.empty else float(s.iloc[0])
    at_end = s[s.index <= s1]
    p1 = float(at_end.iloc[-1])
    return p1 / p0 - 1 if p0 else None


@dataclass
class ScenarioResult:
    scenario: Scenario
    portfolio_return: float | None  # on the invested part, EUR
    covered_weight: float  # share of invested weight with own history or a proxy
    own_data: list[str] = field(default_factory=list)
    proxied: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    per_holding: dict[str, float] = field(default_factory=dict)


def run_scenario(sc: Scenario, weights: Mapping[str, float], prices_base: Mapping[str, pd.Series],
                 benchmark_base: pd.Series | None, betas: Mapping[str, float] | None = None) -> ScenarioResult:
    proxy = window_return(benchmark_base, sc.start, sc.end) if benchmark_base is not None else None
    res = ScenarioResult(sc, None, 0.0)
    total = covered = 0.0
    acc = 0.0
    for t, w in weights.items():
        if w <= 0:
            continue
        total += w
        own = window_return(prices_base[t], sc.start, sc.end) if t in prices_base else None
        if own is not None:
            r = own
            res.own_data.append(t)
        elif proxy is not None:
            r = proxy * (betas or {}).get(t, 1.0)
            res.proxied.append(t)
        else:
            res.missing.append(t)
            continue
        res.per_holding[t] = r
        covered += w
        acc += w * r
    res.covered_weight = covered / total if total else 0.0
    res.portfolio_return = acc / covered if covered else None
    return res


def holding_betas(prices_base: Mapping[str, pd.Series], benchmark_base: pd.Series | None,
                  min_obs: int = 120) -> dict[str, float]:
    """Each holding's own beta to the benchmark, from the daily returns they share. Skipped below `min_obs` days."""
    out: dict[str, float] = {}
    if benchmark_base is None:
        return out
    br = benchmark_base.pct_change()
    for t, s in prices_base.items():
        j = pd.concat([s.pct_change(), br], axis=1, keys=["h", "b"], sort=True).dropna()
        if len(j) >= min_obs and j["b"].var() > 0:
            out[t] = float(j["h"].cov(j["b"]) / j["b"].var())
    return out


def run_all(weights: Mapping[str, float], prices_base: Mapping[str, pd.Series], benchmark_base: pd.Series | None,
            betas: Mapping[str, float] | None = None, scenarios: tuple[Scenario, ...] = SCENARIOS) -> list[ScenarioResult]:
    return [run_scenario(sc, weights, prices_base, benchmark_base, betas) for sc in scenarios]
