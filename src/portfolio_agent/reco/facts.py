"""Turn an Assessment (ledger + market data) into per-position facts for the rules."""

from __future__ import annotations

from datetime import date

from portfolio_agent.analytics.technicals import compute_technicals
from portfolio_agent.assessment import Assessment
from portfolio_agent.config import AppConfig
from portfolio_agent.models import Portfolio
from portfolio_agent.portfolio.tax import tax_flags
from portfolio_agent.reco.engine import PositionFacts


def build_facts(a: Assessment, pf: Portfolio, cfg: AppConfig) -> list[PositionFacts]:
    tax = tax_flags(pf, a.generated_at, tuple(cfg.tax.holding_period_thresholds_days), cfg.tax.lookahead_days)
    out = []
    for v in a.valuation.positions:
        t = v.ticker
        prof = a.profiles.get(t)
        is_etf = bool(prof and prof.quote_type == "ETF")
        sector = None if is_etf or prof is None else prof.sector
        h = a.histories.get(t)
        tech = compute_technicals(h.bars) if h is not None and not h.bars.empty else None
        close = h.bars["close"].dropna() if h is not None else None
        hi20 = float(close.iloc[-20:].max()) if close is not None and len(close) >= 20 else None
        nxt = prof.fundamentals.get("next_earnings") if prof else None
        stale = any(f"{t}:" in i and "stale" in i for i in a.issues) or (h is not None and h.stale)
        price = float(v.price_local) if v.price_local is not None else None
        out.append(PositionFacts(
            ticker=t, symbol=a.resolutions[t].symbol if t in a.resolutions else None,
            name=prof.name if prof else None, is_etf=is_etf, sector=sector, currency=v.currency,
            weight=float(v.weight) if v.weight is not None else None,
            sector_weight=a.allocation["sector"].get(sector) if sector else None,
            pnl_vs_cost=(float(v.unrealised_pnl_local / v.cost_basis_local)
                         if v.unrealised_pnl_local is not None and v.cost_basis_local > 0 else None),
            from_20d_high=(price / hi20 - 1) if price is not None and hi20 else None,
            from_52w_high=tech.pct_from_52w_high if tech else None, ret_1y=tech.ret_1y if tech else None,
            last_move=tech.change_1d if tech else None, volume_ratio=tech.volume_vs_20d if tech else None,
            rsi14=tech.rsi14 if tech else None, trend=tech.trend if tech and tech.sma50 else None,
            ret_3m=tech.ret_3m if tech else None, price=price,
            price_as_of=v.price_as_of.date() if v.price_as_of else None, price_stale=price is None or stale,
            next_earnings=date.fromisoformat(nxt) if nxt else None,
            tax_notes=[f.detail for f in tax if f.ticker == t],
        ))
    return out
