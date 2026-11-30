"""Map Revolut tickers to market-data provider symbols.

Revolut shows bare tickers (e.g. SAP) even for European listings. Yahoo needs an exchange
suffix (SAP.DE). Resolution order:

1. `symbols:` in config.yaml (pinned by you) is always used as-is.
2. Non-European currencies (USD): the ticker itself, with '.' → '-' (BRK.B → BRK-B).
3. Otherwise try exchange suffixes in order, and accept the first listing that
   (a) trades in the position's currency and
   (b) is priced within a sanity band of your own last trade price (split-adjusted).
   That rules out a same-ticker product on another exchange.

Auto-resolved symbols are reported so you can confirm and pin them.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from portfolio_agent.providers.base import DataUnavailable, MarketDataProvider

EU_SUFFIXES: dict[str, tuple[str, ...]] = {
    "EUR": (".DE", ".AS", ".PA", ".MI", ".F", ".MC", ".BR", ".VI", ".HE", ".LS", ".IR"),
    "GBP": (".L",),
    "CHF": (".SW",),
}
SANITY_BAND = (0.5, 2.0)  # accept a candidate priced between 0.5× and 2× your last trade price


@dataclass
class Resolution:
    ticker: str
    symbol: str | None
    method: str  # "config" | "direct" | "auto" | "unresolved"
    note: str = ""


def resolve_symbol(ticker: str, currency: str, provider: MarketDataProvider, pinned: dict[str, str],
                   reference_price: Decimal | None = None, history_days: int = 10) -> Resolution:
    t = ticker.upper()
    if t in pinned:
        return Resolution(t, pinned[t], "config")
    if currency not in EU_SUFFIXES:
        return Resolution(t, t.replace(".", "-"), "direct")

    rejected: list[str] = []
    for suffix in EU_SUFFIXES[currency]:
        cand = t + suffix
        try:
            h = provider.history(cand, history_days)
        except DataUnavailable:
            continue
        if h.currency and h.currency.upper() != currency:
            rejected.append(f"{cand} trades in {h.currency}")
            continue
        last = h.last_close
        if reference_price and last:
            ratio = last / float(reference_price)
            if not SANITY_BAND[0] <= ratio <= SANITY_BAND[1]:
                rejected.append(f"{cand} at {last:.2f} vs your {float(reference_price):.2f}")
                continue
            note = f"{cand} last {last:.2f} {currency} vs your last trade {float(reference_price):.2f}"
        else:
            note = f"{cand} (no reference price to sanity-check)"
        return Resolution(t, cand, "auto", note)
    return Resolution(t, None, "unresolved",
                      "no matching listing" + (f"; rejected: {', '.join(rejected)}" if rejected else "")
                      + f". Pin it in config.yaml under symbols: {{{t}: <SYMBOL>}}")
