"""Manual holdings file, for use instead of (or alongside) the Revolut CSV.

    positions:
      - ticker: AAPL
        quantity: 10
        avg_price: 150.25
        currency: USD
        buy_date: 2024-03-01
        fx_rate: 1.09      # optional: USD per EUR on buy_date; enables EUR cost basis
    cash:                  # optional
      USD: 250.00

Each position becomes one synthetic BUY transaction, so the ledger and P&L maths are the
same as for CSV imports.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

from portfolio_agent.ingest.common import ParseError, ParseResult, parse_timestamp
from portfolio_agent.models import Transaction, TxType, Warning_


class HoldingEntry(BaseModel):
    ticker: str
    quantity: Decimal = Field(gt=0)
    avg_price: Decimal = Field(ge=0)
    currency: str
    buy_date: date
    fx_rate: Decimal | None = Field(default=None, gt=0)

    @field_validator("ticker", "currency")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.strip().upper()


class HoldingsFile(BaseModel):
    positions: list[HoldingEntry] = Field(default_factory=list)
    cash: dict[str, Decimal] = Field(default_factory=dict)


def parse_holdings_yaml(source: str | Path, base_currency: str = "EUR", **_: object) -> ParseResult:
    path = Path(source)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ParseError(f"Invalid YAML in {path}: {exc}") from exc
    data = HoldingsFile.model_validate(raw)
    base = base_currency.upper()
    result = ParseResult(detected_format="holdings-yaml")

    for i, h in enumerate(data.positions, start=1):
        fx = Decimal(1) if h.currency == base else h.fx_rate
        if fx is None:
            result.warnings.append(
                Warning_(message=f"{h.ticker}: no fx_rate given; {base} cost basis unknown", source_row=i)
            )
        cost = h.quantity * h.avg_price
        ts = parse_timestamp(h.buy_date)
        # Fund the purchase with a matching top-up so manual holdings don't show negative cash.
        result.transactions.append(
            Transaction(timestamp=ts, type=TxType.CASH_TOP_UP, raw_type="SYNTHETIC TOP-UP",
                        amount=cost, currency=h.currency, fx_rate=fx, source=path.name, source_row=i)
        )
        result.transactions.append(
            Transaction(timestamp=ts, type=TxType.BUY, raw_type="MANUAL HOLDING", ticker=h.ticker,
                        quantity=h.quantity, price=h.avg_price, amount=cost, currency=h.currency,
                        fx_rate=fx, source=path.name, source_row=i)
        )

    for ccy, amt in data.cash.items():
        ccy = ccy.upper()
        earliest = min((t.timestamp for t in result.transactions), default=parse_timestamp(date.today()))
        result.transactions.append(
            Transaction(timestamp=earliest, type=TxType.CASH_TOP_UP, raw_type="MANUAL CASH",
                        amount=abs(amt), currency=ccy, fx_rate=Decimal(1) if ccy == base else None,
                        source=path.name)
        )

    result.transactions.sort(key=lambda t: t.timestamp)
    return result
