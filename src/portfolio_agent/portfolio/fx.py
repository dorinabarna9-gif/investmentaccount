"""FX conversion and splitting returns into a local-price part and an FX part.

Rates use the *quote-per-base* convention everywhere: units of foreign currency per 1 unit of
base currency (EUR base: EURUSD = 1.08 means 1 EUR buys 1.08 USD).

    value_base = value_local / rate

For a position bought at rate r0 and valued at rate r1:

    total base P&L  = V/r1 − C/r0
                    = (V − C)/r1          ← price effect (local move, at today's FX)
                    + (C/r1 − C/r0)       ← FX effect   (currency move on the original cost)

and, multiplicatively, (1 + R_base) = (1 + R_local) × (1 + R_fx) with R_fx = r0/r1 − 1.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Protocol

from pydantic import BaseModel


class FxRates(Protocol):
    def rate(self, currency: str, on: date | None = None) -> Decimal | None:
        """Quote-per-base rate for `currency` (None if unknown). on=None means latest."""
        ...


class StaticFxRates:
    """Fixed rates, for tests and offline use."""

    def __init__(self, base_currency: str, rates: Mapping[str, Decimal]):
        self.base = base_currency.upper()
        self._rates = {k.upper(): Decimal(v) for k, v in rates.items()}

    def rate(self, currency: str, on: date | None = None) -> Decimal | None:
        c = currency.upper()
        if c == self.base:
            return Decimal(1)
        return self._rates.get(c)


def to_base(amount_local: Decimal, rate: Decimal) -> Decimal:
    if rate <= 0:
        raise ValueError("FX rate must be positive")
    return amount_local / rate


class ReturnSplit(BaseModel):
    local_return: Decimal  # price move in the trade currency
    fx_return: Decimal  # move of the trade currency against base
    total_return_base: Decimal
    pnl_base: Decimal
    price_effect_base: Decimal
    fx_effect_base: Decimal


def split_return(cost_local: Decimal, cost_base: Decimal, value_local: Decimal, rate_now: Decimal) -> ReturnSplit:
    """Split a position's base-currency return into a price part and an FX part.

    cost_base / cost_local gives the position's effective opening rate across all of its lots.
    """
    if cost_local <= 0 or cost_base <= 0:
        raise ValueError("cost must be positive")
    rate_open = cost_local / cost_base
    value_base = to_base(value_local, rate_now)
    local_ret = value_local / cost_local - 1
    fx_ret = rate_open / rate_now - 1
    price_effect = (value_local - cost_local) / rate_now
    fx_effect = cost_local / rate_now - cost_base
    return ReturnSplit(
        local_return=local_ret,
        fx_return=fx_ret,
        total_return_base=value_base / cost_base - 1,
        pnl_base=value_base - cost_base,
        price_effect_base=price_effect,
        fx_effect_base=fx_effect,
    )
