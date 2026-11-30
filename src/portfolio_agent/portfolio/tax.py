"""Flags for *potentially* tax-relevant events. These are flags only, never tax advice.

Rules differ by country of residence. The holding-period thresholds are configurable
(`tax.holding_period_thresholds_days`) and are only used to say "this lot is about to cross N days".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from pydantic import BaseModel

from portfolio_agent.models import ZERO, Portfolio, TxType

TAX_NOTE = "Potentially tax-relevant. Not tax advice; check the rules where you are tax resident."


class TaxFlag(BaseModel):
    kind: str
    ticker: str | None
    detail: str
    date: datetime | None = None


def tax_flags(
    pf: Portfolio,
    now: datetime | None = None,
    holding_thresholds_days: tuple[int, ...] = (365, 730),
    lookahead_days: int = 30,
) -> list[TaxFlag]:
    now = now or datetime.now(UTC)
    year = now.year
    flags: list[TaxFlag] = []

    # Realised gains and losses closed this calendar year, per ticker.
    by_ticker: dict[str, tuple[Decimal, Decimal | None, str]] = {}
    for cl in pf.closed_lots:
        if cl.close_date.year != year:
            continue
        loc, base, ccy = by_ticker.get(cl.ticker, (ZERO, ZERO, cl.currency))
        pb = cl.pnl_base
        by_ticker[cl.ticker] = (loc + cl.pnl_local, None if base is None or pb is None else base + pb, ccy)
    for t, (loc, base, ccy) in sorted(by_ticker.items()):
        kind = "realised_gain" if loc >= 0 else "realised_loss"
        base_txt = f"{base:,.2f} {pf.base_currency}" if base is not None else f"{pf.base_currency} n/a"
        flags.append(TaxFlag(kind=kind, ticker=t,
                             detail=f"{year} realised P&L: {loc:,.2f} {ccy} / {base_txt}"))

    # Open lots about to cross a holding-period threshold.
    for pos in pf.open_positions():
        for lot in pos.lots:
            age = (now - lot.open_date).days
            for th in holding_thresholds_days:
                if 0 <= th - age <= lookahead_days:
                    flags.append(TaxFlag(
                        kind="holding_period", ticker=pos.ticker,
                        date=lot.open_date + timedelta(days=th),
                        detail=f"Lot of {lot.quantity.normalize()} bought {lot.open_date:%Y-%m-%d} "
                               f"reaches {th} days held in {th - age} days",
                    ))

    # Dividends this year (withholding tax may apply).
    divs = [cf for cf in pf.cash_flows if cf.kind == TxType.DIVIDEND and cf.timestamp.year == year]
    if divs:
        tickers = sorted({cf.ticker or "?" for cf in divs})
        flags.append(TaxFlag(kind="dividends", ticker=None,
                             detail=f"{len(divs)} dividend payment(s) in {year} ({', '.join(tickers)}); "
                                    "foreign withholding tax may apply"))
    return flags
