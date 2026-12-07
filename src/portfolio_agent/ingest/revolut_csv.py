"""Parser for the Revolut stocks "Account statement" CSV export.

Known layout (column names vary slightly between app versions):

    Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate
    2024-01-03T15:00:00.000Z,AAPL,BUY - MARKET,10,USD 100.00,USD 1000.00,USD,1.10

Older exports use '$1,000.00'-style amounts and day-first dates. The parser:
  * detects the column layout from the header row (case/spacing-insensitive aliases)
  * sniffs comma or semicolon delimiters and strips a UTF-8 BOM
  * keeps Decimal precision and records a warning for every row it skips or cannot classify
  * rejects the Revolut *P&L* ("Profit and Loss") statement, which has a different shape.

FX Rate convention: Revolut reports the rate between the account's base currency and the
trade currency. By default we read it as *quote per base* (USD per EUR ≈ 1.08). If your
export looks inverted (≈ 0.92), set `revolut.fx_rate_convention: base_per_quote` in
config.yaml and the parser inverts it.
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal
from pathlib import Path
from typing import Literal

from portfolio_agent.ingest.common import (
    ParseError,
    ParseResult,
    parse_amount,
    parse_timestamp,
)
from portfolio_agent.models import Transaction, TxType, Warning_

FxConvention = Literal["quote_per_base", "base_per_quote"]

_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("date", "date (utc)", "datetime", "time", "completed date"),
    "ticker": ("ticker", "symbol"),
    "type": ("type", "transaction type"),
    "quantity": ("quantity", "qty", "shares"),
    "price": ("price per share", "price", "share price"),
    "total": ("total amount", "total", "amount", "value"),
    "currency": ("currency", "ccy"),
    "fx_rate": ("fx rate", "fx", "exchange rate", "fxrate"),
}
_REQUIRED = ("date", "type", "total")
_PNL_MARKERS = ("income from sells", "gross pnl", "cost basis", "date acquired", "date sold")


def classify_type(raw: str) -> TxType:
    t = " ".join(raw.upper().replace("_", " ").split())
    if t.startswith("BUY"):
        return TxType.BUY
    if t.startswith("SELL"):
        return TxType.SELL
    if "DIVIDEND" in t and "TAX" in t:
        return TxType.DIVIDEND_TAX
    if t.startswith("DIVIDEND"):
        return TxType.DIVIDEND
    if t.startswith("CASH TOP") or t == "TOP-UP" or t == "TOPUP":
        return TxType.CASH_TOP_UP
    if t.startswith("CASH WITHDRAWAL") or t == "WITHDRAWAL":
        return TxType.CASH_WITHDRAWAL
    if "FEE" in t:
        return TxType.FEE
    if "SPLIT" in t:
        return TxType.STOCK_SPLIT
    if t.startswith("TRANSFER"):
        return TxType.TRANSFER
    return TxType.OTHER


def _map_columns(header: list[str]) -> dict[str, int]:
    normalised = [" ".join(h.strip().lower().split()) for h in header]
    if any(marker in h for h in normalised for marker in _PNL_MARKERS):
        raise ParseError(
            "This looks like a Revolut P&L statement, not the 'Account statement'. "
            "Export: Stocks → ⋯ → Documents → Account statement → Excel/CSV."
        )
    mapping: dict[str, int] = {}
    for field, aliases in _ALIASES.items():
        for i, h in enumerate(normalised):
            if h in aliases:
                mapping[field] = i
                break
    missing = [f for f in _REQUIRED if f not in mapping]
    if missing:
        raise ParseError(f"Missing required column(s) {missing}; header was {header}")
    return mapping


def parse_revolut_csv(
    source: str | Path | io.TextIOBase,
    base_currency: str = "EUR",
    fx_rate_convention: FxConvention = "quote_per_base",
) -> ParseResult:
    if isinstance(source, (str, Path)):
        text = Path(source).read_text(encoding="utf-8-sig")
        source_name = Path(source).name
    else:
        text = source.read()
        source_name = "stream"
    text = text.lstrip("﻿")
    if not text.strip():
        raise ParseError("File is empty")

    try:
        dialect = csv.Sniffer().sniff(text.splitlines()[0], delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = list(reader)
    header, body = rows[0], rows[1:]
    cols = _map_columns(header)
    base = base_currency.upper()

    result = ParseResult(detected_format=f"revolut-account-statement ({len(header)} cols, '{delimiter}')")

    def cell(row: list[str], field: str) -> str:
        idx = cols.get(field)
        return row[idx].strip() if idx is not None and idx < len(row) else ""

    for line_no, row in enumerate(body, start=2):
        if not any(c.strip() for c in row):
            continue
        try:
            raw_type = cell(row, "type")
            tx_type = classify_type(raw_type)
            ts = parse_timestamp(cell(row, "date"))
            ticker = cell(row, "ticker").upper() or None

            qty = parse_amount(cell(row, "quantity"))[0]
            price, price_ccy = parse_amount(cell(row, "price"))
            total, total_ccy = parse_amount(cell(row, "total"))
            currency = (cell(row, "currency").upper() or total_ccy or price_ccy or "").strip()
            if not currency:
                raise ValueError("no currency in row")

            fx_raw = parse_amount(cell(row, "fx_rate"))[0]
            fx: Decimal | None
            if currency == base:
                fx = Decimal(1)
            elif fx_raw is None or fx_raw == 0:
                fx = None
            else:
                fx = fx_raw if fx_rate_convention == "quote_per_base" else Decimal(1) / fx_raw

            if tx_type in (TxType.BUY, TxType.SELL):
                if not ticker or qty is None or qty == 0:
                    raise ValueError(f"{tx_type} row without ticker/quantity")
                if total is None:
                    if price is None:
                        raise ValueError(f"{tx_type} row without total or price")
                    total = abs(qty) * price

            if tx_type == TxType.OTHER:
                result.warnings.append(
                    Warning_(message=f"Unrecognised transaction type {raw_type!r}: ignored", source_row=line_no)
                )

            result.transactions.append(
                Transaction(
                    timestamp=ts,
                    type=tx_type,
                    raw_type=raw_type,
                    ticker=ticker,
                    # Split rows can carry a negative quantity (reverse splits), so keep the sign there.
                    quantity=(qty if tx_type == TxType.STOCK_SPLIT else (abs(qty) if qty is not None else None)),
                    price=abs(price) if price is not None else None,
                    amount=abs(total) if total is not None else Decimal(0),
                    currency=currency,
                    fx_rate=fx,
                    source=source_name,
                    source_row=line_no,
                )
            )
            if fx is None and tx_type in (TxType.BUY, TxType.SELL, TxType.DIVIDEND):
                result.warnings.append(
                    Warning_(
                        message=f"No FX rate for {currency}->{base}; base-currency values unknown for this row",
                        source_row=line_no,
                    )
                )
        except (ValueError, ArithmeticError) as exc:
            result.warnings.append(Warning_(message=f"Skipped row: {exc}", source_row=line_no))

    result.transactions.sort(key=lambda t: (t.timestamp, t.source_row or 0))
    return result
