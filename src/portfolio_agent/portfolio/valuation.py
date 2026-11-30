"""Mark open positions to market. Prices and FX are passed in, so this module does no I/O.

From Phase 2, market-data providers supply the prices and rates, and each quote's `as_of`
is carried through so reports can show how fresh the data is.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field

from portfolio_agent.models import ZERO, Portfolio, Position
from portfolio_agent.portfolio.fx import FxRates, ReturnSplit, split_return


class PositionValuation(BaseModel):
    ticker: str
    currency: str
    quantity: Decimal
    price_local: Decimal | None
    price_as_of: datetime | None = None
    market_value_local: Decimal | None
    market_value_base: Decimal | None
    cost_basis_local: Decimal
    cost_basis_base: Decimal | None
    unrealised_pnl_local: Decimal | None
    unrealised_pnl_base: Decimal | None
    split: ReturnSplit | None
    weight: Decimal | None = None  # share of invested market value (base), excluding cash
    missing: list[str] = Field(default_factory=list)


class PortfolioValuation(BaseModel):
    base_currency: str
    positions: list[PositionValuation]
    invested_value_base: Decimal | None
    cash_base: Decimal | None
    total_value_base: Decimal | None
    unrealised_pnl_base: Decimal | None
    realised_pnl_base: Decimal | None
    dividends_base: Decimal | None
    missing: list[str] = Field(default_factory=list)


def value_position(pos: Position, price: Decimal | None, rate_now: Decimal | None,
                   price_as_of: datetime | None = None) -> PositionValuation:
    missing: list[str] = []
    if price is None:
        missing.append(f"{pos.ticker}: no price")
    if rate_now is None:
        missing.append(f"{pos.currency}: no current FX rate")
    if pos.cost_basis_base is None:
        missing.append(f"{pos.ticker}: base cost basis unknown (missing trade-date FX)")

    mv_local = pos.quantity * price if price is not None else None
    mv_base = mv_local / rate_now if mv_local is not None and rate_now else None
    split = None
    if mv_local is not None and rate_now and pos.cost_basis_base and pos.cost_basis_local > 0:
        split = split_return(pos.cost_basis_local, pos.cost_basis_base, mv_local, rate_now)

    return PositionValuation(
        ticker=pos.ticker, currency=pos.currency, quantity=pos.quantity,
        price_local=price, price_as_of=price_as_of,
        market_value_local=mv_local, market_value_base=mv_base,
        cost_basis_local=pos.cost_basis_local, cost_basis_base=pos.cost_basis_base,
        unrealised_pnl_local=(mv_local - pos.cost_basis_local) if mv_local is not None else None,
        unrealised_pnl_base=split.pnl_base if split else None,
        split=split, missing=missing,
    )


def _sum_opt(values: list[Decimal | None]) -> Decimal | None:
    if any(v is None for v in values):
        return None
    return sum((v for v in values if v is not None), ZERO)


def value_portfolio(pf: Portfolio, prices: Mapping[str, Decimal], fx: FxRates,
                    price_times: Mapping[str, datetime] | None = None) -> PortfolioValuation:
    price_times = price_times or {}
    vals = [
        value_position(p, prices.get(p.ticker), fx.rate(p.currency), price_times.get(p.ticker))
        for p in pf.open_positions()
    ]
    invested = _sum_opt([v.market_value_base for v in vals])
    if invested:
        for v in vals:
            if v.market_value_base is not None:
                v.weight = v.market_value_base / invested

    cash_parts: list[Decimal | None] = []
    missing = [m for v in vals for m in v.missing]
    for ccy, bal in pf.cash.items():
        r = fx.rate(ccy)
        if r is None:
            missing.append(f"{ccy}: no FX rate for cash")
        cash_parts.append(bal / r if r else None)
    cash_base = _sum_opt(cash_parts)

    return PortfolioValuation(
        base_currency=pf.base_currency,
        positions=vals,
        invested_value_base=invested,
        cash_base=cash_base,
        total_value_base=_sum_opt([invested, cash_base]),
        unrealised_pnl_base=_sum_opt([v.unrealised_pnl_base for v in vals]),
        realised_pnl_base=_sum_opt([p.realised_pnl_base for p in pf.positions.values()]),
        dividends_base=_sum_opt([p.dividends_base for p in pf.positions.values()]),
        missing=missing,
    )
