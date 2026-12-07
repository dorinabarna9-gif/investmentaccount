"""Build a full, sourced portfolio assessment from the ledger plus market data.

Nothing here guesses. A value that can't be fetched is None and goes into `issues`; reports say
"n/a" and list why.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pandas as pd

from portfolio_agent.analytics.price_adjust import SplitEvent, repair_unadjusted_splits
from portfolio_agent.config import AppConfig
from portfolio_agent.models import Portfolio
from portfolio_agent.portfolio.fx import StaticFxRates
from portfolio_agent.portfolio.metrics import (
    RiskMetrics,
    concentration,
    group_weights,
    holdings_value_series,
    risk_metrics,
    to_base_series,
    top_correlations,
)
from portfolio_agent.portfolio.valuation import PortfolioValuation, value_portfolio
from portfolio_agent.providers.base import (
    DataUnavailable,
    MarketDataProvider,
    PriceHistory,
    Profile,
)
from portfolio_agent.symbols import Resolution, resolve_symbol

MACRO = [
    ("S&P 500", "^GSPC"), ("Nasdaq Composite", "^IXIC"), ("Euro Stoxx 50", "^STOXX50E"),
    ("VIX", "^VIX"), ("US 10Y yield (%)", "^TNX"), ("EUR/USD", "EURUSD=X"),
]


@dataclass
class SourcedValue:
    label: str
    symbol: str
    value: float | None
    change_1d: float | None
    as_of: datetime | None
    source: str
    stale: bool = False


@dataclass
class Assessment:
    generated_at: datetime
    base_currency: str
    valuation: PortfolioValuation
    resolutions: dict[str, Resolution]
    histories: dict[str, PriceHistory]  # by Revolut ticker
    profiles: dict[str, Profile]
    fx_rates: dict[str, float]
    fx_as_of: dict[str, datetime | None]
    risk: RiskMetrics | None
    allocation: dict[str, dict[str, float]]  # dimension → label → weight
    concentration: dict[str, float]
    correlations: list[tuple[str, str, float]]
    macro: list[SourcedValue]
    benchmark: str
    issues: list[str] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)


def repaired_history(h: PriceHistory, pf: Portfolio, ticker: str, issues: list[str]) -> PriceHistory:
    """Apply statement split ratios to fix unadjusted provider history; record what was done."""
    splits = [SplitEvent(s.timestamp.date(), float(s.ratio)) for s in pf.splits if s.ticker == ticker]
    bars, notes = repair_unadjusted_splits(h.bars, splits)
    issues += [f"{ticker} ({h.symbol}): {n}" for n in notes]
    return replace(h, bars=bars)


def fresh_history(provider: MarketDataProvider, symbol: str, days: int) -> PriceHistory:
    """Long history plus the newest bars from a short request.

    Yahoo's long-range daily series can lag by a day or more (seen on EURUSD=X: the 1-year series
    ended 2026-11-27 while the 14-day one had 2026-11-30), so the two are merged, newest wins.
    """
    long = provider.history(symbol, days)
    try:
        short = provider.history(symbol, 14)
    except DataUnavailable:
        return long
    if short.as_of and (long.as_of is None or short.as_of > long.as_of):
        merged = short.bars.combine_first(long.bars).sort_index()
        return replace(long, bars=merged, stale=long.stale and short.stale)
    return long


def _fx_symbol(base: str, ccy: str) -> str:
    return f"{base}{ccy}=X"  # e.g. EURUSD=X = USD per EUR = our quote-per-base convention


def _is_stale(as_of: datetime | None, max_age_days: int, now: datetime) -> bool:
    return as_of is None or (now - as_of) > timedelta(days=max_age_days)


def market_snapshot(provider: MarketDataProvider, max_age_days: int, now: datetime) -> tuple[list[SourcedValue], list[str]]:
    out, issues = [], []
    for label, sym in MACRO:
        try:
            h = provider.history(sym, 14)
            c = h.bars["close"]
            chg = float(c.iloc[-1] / c.iloc[-2] - 1) if len(c) > 1 else None
            out.append(SourcedValue(label, sym, h.last_close, chg, h.as_of, h.source,
                                    h.stale or _is_stale(h.as_of, max_age_days, now)))
        except DataUnavailable as exc:
            out.append(SourcedValue(label, sym, None, None, None, provider.name))
            issues.append(f"Market snapshot {label}: {exc}")
    return out, issues


def assess(pf: Portfolio, cfg: AppConfig, provider: MarketDataProvider, now: datetime | None = None,
           include_macro: bool = True) -> Assessment:
    now = now or datetime.now(UTC)
    md = cfg.market_data
    base = pf.base_currency
    issues: list[str] = []
    sources: set[str] = set()
    days = md.lookback_days + 10

    # 1. FX: one daily series per non-base currency in positions or cash.
    currencies = {p.currency for p in pf.open_positions()} | {c for c, v in pf.cash.items() if v}
    fx_series: dict[str, pd.Series] = {}
    fx_now: dict[str, float] = {}
    fx_as_of: dict[str, datetime | None] = {}
    for ccy in sorted(currencies - {base}):
        sym = _fx_symbol(base, ccy)
        try:
            h = fresh_history(provider, sym, days)
            fx_series[ccy] = h.bars["close"]
            fx_now[ccy] = float(h.bars["close"].iloc[-1])
            fx_as_of[ccy] = h.as_of
            sources.add(f"{h.source}:{sym}")
            if h.stale or _is_stale(h.as_of, md.max_price_age_days, now):
                issues.append(f"FX {sym} is stale (as of {h.as_of:%Y-%m-%d})" if h.as_of else f"FX {sym} stale")
        except DataUnavailable as exc:
            issues.append(f"FX {base}/{ccy} unavailable: {exc}")

    # 2. Prices per open position.
    resolutions: dict[str, Resolution] = {}
    histories: dict[str, PriceHistory] = {}
    prices: dict[str, Decimal] = {}
    price_times: dict[str, datetime] = {}
    for pos in pf.open_positions():
        ref = pos.lots[-1].cost_per_share_local if pos.lots else None
        res = resolve_symbol(pos.ticker, pos.currency, provider, cfg.symbols, ref)
        resolutions[pos.ticker] = res
        if res.symbol is None:
            issues.append(f"{pos.ticker}: symbol unresolved: {res.note}")
            continue
        try:
            h = fresh_history(provider, res.symbol, days)
        except DataUnavailable as exc:
            issues.append(f"{pos.ticker} ({res.symbol}): no price data: {exc}")
            continue
        if h.currency and h.currency.upper() != pos.currency:
            issues.append(f"{pos.ticker}: {res.symbol} is quoted in {h.currency} but the position is in "
                          f"{pos.currency}; price not used. Pin the right listing under `symbols:`")
            continue
        h = repaired_history(h, pf, pos.ticker, issues)
        histories[pos.ticker] = h
        sources.add(f"{h.source}:{res.symbol}")
        if h.last_close is not None and h.as_of is not None:
            prices[pos.ticker] = Decimal(str(h.last_close))
            price_times[pos.ticker] = h.as_of
        if h.stale or _is_stale(h.as_of, md.max_price_age_days, now):
            issues.append(f"{pos.ticker}: price is stale (as of {h.as_of:%Y-%m-%d})" if h.as_of
                          else f"{pos.ticker}: no recent price")

    # 3. Valuation (EUR) from the ledger.
    fx_rates = StaticFxRates(base, {c: Decimal(str(r)) for c, r in fx_now.items()})
    valuation = value_portfolio(pf, prices, fx_rates, price_times)
    issues += [m for m in valuation.missing if m not in " ".join(issues)]

    # 4. Profiles: sector, country, type.
    profiles: dict[str, Profile] = {}
    for t, res in resolutions.items():
        if res.symbol:
            try:
                profiles[t] = provider.profile(res.symbol)
            except DataUnavailable as exc:
                issues.append(f"{t}: profile unavailable: {exc}")

    weights = {v.ticker: float(v.weight) for v in valuation.positions if v.weight is not None}

    def sector_label(t: str) -> str:
        p = profiles.get(t)
        if p is None:
            return "Unknown"
        if p.quote_type == "ETF":
            return f"ETF: {p.category}" if p.category else "ETF (no look-through)"
        return p.sector or "Unknown"

    def country_label(t: str) -> str:
        p = profiles.get(t)
        if p is None:
            return "Unknown"
        if p.quote_type == "ETF":
            return "ETF (no look-through)"
        return p.country or "Unknown"

    currency_of = {p.ticker: p.currency for p in pf.open_positions()}
    allocation = {
        "position": dict(sorted(weights.items(), key=lambda kv: -kv[1])),
        "sector": group_weights(weights, {t: sector_label(t) for t in weights}),
        "country": group_weights(weights, {t: country_label(t) for t in weights}),
        "currency": group_weights(weights, currency_of),
    }

    # 5. Risk: current holdings simulated over the lookback window, in EUR.
    prices_base: dict[str, pd.Series] = {}
    for t, h in histories.items():
        ccy = currency_of[t]
        if ccy != base and ccy not in fx_series:
            continue
        prices_base[t] = to_base_series(h.bars["close"], fx_series.get(ccy))
    qty = {p.ticker: float(p.quantity) for p in pf.open_positions() if p.ticker in prices_base}
    holding_values = holdings_value_series(qty, prices_base)
    risk = None
    correlations: list[tuple[str, str, float]] = []
    if len(holding_values) > 30:
        bench_base = None
        try:
            bh = fresh_history(provider, cfg.benchmark, days)
            sources.add(f"{bh.source}:{cfg.benchmark}")
            bccy = (bh.currency or "USD").upper()
            if bccy == base:
                bench_base = bh.bars["close"]
            elif bccy in fx_series:
                bench_base = to_base_series(bh.bars["close"], fx_series[bccy])
            else:
                issues.append(f"Benchmark {cfg.benchmark} is in {bccy} with no {base}/{bccy} FX; beta not computed")
        except DataUnavailable as exc:
            issues.append(f"Benchmark {cfg.benchmark} unavailable: {exc}")
        risk = risk_metrics(holding_values.sum(axis=1), bench_base, cfg.risk_free_rate)
        correlations = top_correlations(holding_values)
        if len(holding_values) < 200:
            issues.append(f"Risk metrics use only {len(holding_values)} trading days (the shortest common history)")
    else:
        issues.append("Not enough overlapping price history for risk metrics")

    macro: list[SourcedValue] = []
    if include_macro:
        macro, macro_issues = market_snapshot(provider, md.max_price_age_days, now)
        issues += macro_issues

    return Assessment(
        generated_at=now, base_currency=base, valuation=valuation, resolutions=resolutions,
        histories=histories, profiles=profiles, fx_rates=fx_now, fx_as_of=fx_as_of, risk=risk,
        allocation=allocation, concentration=concentration(weights), correlations=correlations,
        macro=macro, benchmark=cfg.benchmark, issues=issues, sources=sources,
    )
