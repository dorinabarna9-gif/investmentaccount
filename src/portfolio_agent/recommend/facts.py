"""Collect the sourced facts about one holding that rules and the model work from.

Everything is derived from data already fetched (ledger, prices, profile). Nothing is estimated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from portfolio_agent.analytics.technicals import Technicals, compute_technicals
from portfolio_agent.assessment import Assessment
from portfolio_agent.models import Portfolio


@dataclass
class PositionFacts:
    ticker: str
    name: str | None
    symbol: str | None
    is_etf: bool
    sector: str | None
    currency: str
    weight: float | None  # share of invested value
    sector_weight: float | None
    currency_weight: float | None
    price: float | None
    price_as_of: datetime | None
    price_stale: bool
    pnl_vs_cost_pct: float | None  # local currency, price vs average FIFO cost
    pnl_base: float | None
    value_base: float | None
    quantity: float
    tech: Technicals | None
    drawdown_20d_high: float | None
    next_earnings_days: int | None
    next_earnings: str | None
    tax_notes: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


def _earnings_days(raw: object, now: datetime) -> tuple[int | None, str | None]:
    if not raw:
        return None, None
    try:
        d = date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None, None
    return (d - now.date()).days, d.isoformat()


def build_facts(pf: Portfolio, a: Assessment, ticker: str, max_age_days: int = 4,
                tax_flags: list | None = None, now: datetime | None = None) -> PositionFacts | None:
    now = now or datetime.now(UTC)
    pos = pf.positions.get(ticker)
    if pos is None or not pos.is_open:
        return None
    val = next((v for v in a.valuation.positions if v.ticker == ticker), None)
    h = a.histories.get(ticker)
    prof = a.profiles.get(ticker)
    issues = [i for i in a.issues if i.startswith(f"{ticker}:") or i.startswith(f"{ticker} (")]

    tech = None
    dd20 = None
    if h is not None and not h.bars.empty:
        tech = compute_technicals(h.bars)
        c = h.bars["close"].dropna()
        if len(c) >= 20:
            dd20 = float(c.iloc[-1] / c.iloc[-20:].max() - 1)

    price = float(val.price_local) if val and val.price_local is not None else None
    pnl_pct = None
    if price is not None and pos.cost_basis_local > 0:
        pnl_pct = float((val.price_local * pos.quantity - pos.cost_basis_local) / pos.cost_basis_local)  # type: ignore[union-attr]

    is_etf = bool(prof and prof.quote_type == "ETF")
    sector = None if is_etf else (prof.sector if prof else None)
    stale = h is None or h.stale or h.as_of is None or (now - h.as_of).days > max_age_days
    days, nxt = _earnings_days((prof.fundamentals if prof else {}).get("next_earnings"), now)
    tax_notes = [f.detail for f in (tax_flags or []) if f.ticker == ticker and f.kind == "holding_period"]

    return PositionFacts(
        ticker=ticker, name=prof.name if prof else None, symbol=a.resolutions[ticker].symbol if ticker in a.resolutions else None,
        is_etf=is_etf, sector=sector, currency=pos.currency,
        weight=float(val.weight) if val and val.weight is not None else None,
        sector_weight=a.allocation["sector"].get(sector) if sector else None,
        currency_weight=a.allocation["currency"].get(pos.currency),
        price=price, price_as_of=val.price_as_of if val else None, price_stale=stale,
        pnl_vs_cost_pct=pnl_pct,
        pnl_base=float(val.unrealised_pnl_base) if val and val.unrealised_pnl_base is not None else None,
        value_base=float(val.market_value_base) if val and val.market_value_base is not None else None,
        quantity=float(pos.quantity), tech=tech, drawdown_20d_high=dd20,
        next_earnings_days=days, next_earnings=nxt, tax_notes=tax_notes, issues=issues,
    )
