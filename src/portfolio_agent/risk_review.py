"""Profile-driven risk review: target progress, risk fit, historical stress and review flags in one result."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import pandas as pd

from portfolio_agent.assessment import Assessment, fresh_history, repaired_history
from portfolio_agent.config import AppConfig
from portfolio_agent.models import Portfolio
from portfolio_agent.portfolio.metrics import to_base_series
from portfolio_agent.portfolio.stress import (
    SCENARIOS,
    ScenarioResult,
    holding_betas,
    run_all,
)
from portfolio_agent.portfolio.targets import (
    Finding,
    downside_findings,
    profile_consistency,
    review_flags,
    risk_vs_target,
    structure_flags,
    target_progress,
)
from portfolio_agent.providers.base import DataUnavailable, MarketDataProvider


@dataclass
class RiskReview:
    progress: list[Finding]
    fit: list[Finding]
    downside: list[Finding]
    flags: list[Finding]
    consistency: list[Finding]
    scenarios: list[ScenarioResult]
    issues: list[str] = field(default_factory=list)


def build_risk_review(pf: Portfolio, cfg: AppConfig, provider: MarketDataProvider, a: Assessment,
                      now: datetime | None = None) -> RiskReview:
    now = now or datetime.now(UTC)
    base = a.base_currency
    profile = cfg.profile
    issues: list[str] = []

    weights = {v.ticker: float(v.weight) for v in a.valuation.positions if v.weight is not None}
    values = {v.ticker: float(v.market_value_base) for v in a.valuation.positions if v.market_value_base is not None}
    is_etf = {t: (p.quote_type == "ETF") for t, p in a.profiles.items()}
    currency_of = {p.ticker: p.currency for p in pf.open_positions()}

    # Long histories, enough to replay the earliest scenario.
    days = (now.date() - min(s.start for s in SCENARIOS)).days + 20
    fx: dict[str, pd.Series] = {}
    for ccy in sorted(set(currency_of.values()) - {base}):
        try:
            fx[ccy] = fresh_history(provider, f"{base}{ccy}=X", days).bars["close"]
        except DataUnavailable as exc:
            issues.append(f"Stress test: FX {base}/{ccy} unavailable ({exc})")
    prices_base: dict[str, pd.Series] = {}
    for t, res in a.resolutions.items():
        if res.symbol is None or t not in weights:
            continue
        ccy = currency_of[t]
        if ccy != base and ccy not in fx:
            continue
        try:
            h = repaired_history(fresh_history(provider, res.symbol, days), pf, t, issues)
        except DataUnavailable as exc:
            issues.append(f"Stress test: {t} history unavailable ({exc})")
            continue
        prices_base[t] = to_base_series(h.bars["close"], fx.get(ccy))
    bench: pd.Series | None = None
    try:
        bh = fresh_history(provider, cfg.benchmark, days)
        bccy = (bh.currency or "USD").upper()
        bench = bh.bars["close"] if bccy == base else to_base_series(bh.bars["close"], fx[bccy]) if bccy in fx else None
    except DataUnavailable as exc:
        issues.append(f"Stress test: benchmark {cfg.benchmark} unavailable ({exc})")

    # A holding too young for a scenario is proxied by the index times ITS OWN beta (1.0 if it has too little history).
    scenarios = run_all(weights, prices_base, bench, holding_betas(prices_base, bench))
    rf = cfg.risk_free_rate
    target = profile.objectives.target_range
    return RiskReview(
        progress=target_progress(a.risk, target),
        fit=risk_vs_target(a.risk, target, rf, profile.limits),
        downside=downside_findings(scenarios, a.risk, profile),
        flags=review_flags(weights, values, is_etf, a.allocation["sector"], a.allocation["currency"], profile.limits)
        + structure_flags(values, is_etf, profile),
        consistency=profile_consistency(profile, rf),
        scenarios=scenarios,
        issues=issues,
    )
