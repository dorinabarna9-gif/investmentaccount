import io
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from portfolio_agent.ingest.common import ParseError, parse_amount, parse_timestamp
from portfolio_agent.ingest.revolut_csv import classify_type, parse_revolut_csv
from portfolio_agent.models import TxType


@pytest.mark.parametrize(
    ("raw", "value", "ccy"),
    [
        ("USD 1,234.56", "1234.56", "USD"),
        ("$1,234.56", "1234.56", "USD"),
        ("-$0.12", "-0.12", "USD"),
        ("$-0.12", "-0.12", "USD"),
        ("USD -500", "-500", "USD"),
        ("€12.30", "12.30", "EUR"),
        ("£7", "7", "GBP"),
        ("12.34 USD", "12.34", "USD"),
        ("1234.5", "1234.5", None),
        ("12,34", "12.34", None),
        ("(5.00)", "-5.00", None),
        ("0.000123", "0.000123", None),
    ],
)
def test_parse_amount(raw: str, value: str, ccy: str | None) -> None:
    v, c = parse_amount(raw)
    assert v == Decimal(value)
    assert c == ccy


def test_parse_amount_empty_and_bad() -> None:
    assert parse_amount("") == (None, None)
    assert parse_amount(None) == (None, None)
    with pytest.raises(ValueError):
        parse_amount("USD abc")


@pytest.mark.parametrize(
    "raw",
    ["2024-01-03T15:00:00.000Z", "2024-01-03T15:00:00Z", "2024-01-03 15:00:00", "03/01/2024 15:00:00",
     "2024-01-03T16:00:00+01:00"],
)
def test_parse_timestamp_variants(raw: str) -> None:
    assert parse_timestamp(raw) == datetime(2024, 1, 3, 15, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("BUY - MARKET", TxType.BUY),
        ("BUY - LIMIT", TxType.BUY),
        ("SELL - STOP", TxType.SELL),
        ("DIVIDEND", TxType.DIVIDEND),
        ("DIVIDEND TAX (CORRECTION)", TxType.DIVIDEND_TAX),
        ("CASH TOP-UP", TxType.CASH_TOP_UP),
        ("CASH WITHDRAWAL", TxType.CASH_WITHDRAWAL),
        ("CUSTODY FEE", TxType.FEE),
        ("CUSTODY_FEE", TxType.FEE),
        ("STOCK SPLIT", TxType.STOCK_SPLIT),
        ("TRANSFER FROM REVOLUT BANK LTD TO REVOLUT SECURITIES EUROPE UAB", TxType.TRANSFER),
        ("SPINOFF", TxType.OTHER),
    ],
)
def test_classify_type(raw: str, expected: TxType) -> None:
    assert classify_type(raw) == expected


def test_parse_v2_statement(v2_csv) -> None:
    res = parse_revolut_csv(v2_csv, base_currency="EUR")
    assert len(res.transactions) == 9
    assert res.warnings == []
    buy = res.transactions[1]
    assert buy.type == TxType.BUY
    assert buy.ticker == "AAPL"
    assert buy.quantity == Decimal(10)
    assert buy.price == Decimal("100.00")
    assert buy.amount == Decimal("1000.00")
    assert buy.currency == "USD"
    assert buy.fx_rate == Decimal("1.10")
    assert buy.source_row == 3
    fee = next(t for t in res.transactions if t.type == TxType.FEE)
    assert fee.amount == Decimal("0.12")  # amounts are stored unsigned


def test_legacy_matches_v2(v2_csv, legacy_csv) -> None:
    """Same economic content in both export styles should give identical transactions."""
    a = parse_revolut_csv(v2_csv)
    b = parse_revolut_csv(legacy_csv)
    strip = lambda t: (t.timestamp, t.type, t.ticker, t.quantity, t.amount, t.currency, t.fx_rate)
    known_b = [t for t in b.transactions if t.type != TxType.OTHER]
    assert [strip(t) for t in a.transactions] == [strip(t) for t in known_b]
    # The unknown SPINOFF row gets a warning instead of being silently dropped.
    assert any("SPINOFF" in w.message and w.source_row == 12 for w in b.warnings)


def test_semicolon_delimiter_and_aliases() -> None:
    csv_text = (
        "date;symbol;type;qty;price;amount;currency;exchange rate\n"
        "2024-01-03;NVDA;BUY - MARKET;1.5;USD 400;USD 600;USD;1.1\n"
    )
    res = parse_revolut_csv(io.StringIO(csv_text))
    (tx,) = res.transactions
    assert tx.ticker == "NVDA" and tx.quantity == Decimal("1.5") and tx.amount == Decimal(600)


def test_base_currency_trade_gets_unit_fx() -> None:
    csv_text = "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n" \
               "2024-01-03,ASML,BUY - MARKET,1,EUR 700,EUR 700,EUR,\n"
    (tx,) = parse_revolut_csv(io.StringIO(csv_text), base_currency="EUR").transactions
    assert tx.fx_rate == Decimal(1)


def test_missing_fx_warns() -> None:
    csv_text = "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n" \
               "2024-01-03,AAPL,BUY - MARKET,1,USD 100,USD 100,USD,\n"
    res = parse_revolut_csv(io.StringIO(csv_text), base_currency="EUR")
    assert res.transactions[0].fx_rate is None
    assert any("No FX rate" in w.message for w in res.warnings)


def test_inverted_fx_convention() -> None:
    csv_text = "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n" \
               "2024-01-03,AAPL,BUY - MARKET,1,USD 100,USD 100,USD,0.8\n"
    (tx,) = parse_revolut_csv(io.StringIO(csv_text), fx_rate_convention="base_per_quote").transactions
    assert tx.fx_rate == Decimal("1.25")


def test_total_falls_back_to_qty_times_price() -> None:
    csv_text = "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n" \
               "2024-01-03,AAPL,BUY - MARKET,3,USD 10,,USD,1.1\n"
    (tx,) = parse_revolut_csv(io.StringIO(csv_text)).transactions
    assert tx.amount == Decimal(30)


def test_bad_rows_are_skipped_with_warning() -> None:
    csv_text = (
        "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n"
        "not-a-date,AAPL,BUY - MARKET,1,USD 1,USD 1,USD,1.1\n"
        "2024-01-03,,BUY - MARKET,1,USD 1,USD 1,USD,1.1\n"
        "2024-01-04,AAPL,BUY - MARKET,1,USD 1,USD 1,USD,1.1\n"
    )
    res = parse_revolut_csv(io.StringIO(csv_text))
    assert len(res.transactions) == 1
    assert [w.source_row for w in res.warnings] == [2, 3]


def test_rejects_pnl_statement() -> None:
    csv_text = "Date acquired,Date sold,Symbol,Quantity,Cost basis,Gross proceeds,Gross PnL,Currency\n"
    with pytest.raises(ParseError, match="P&L statement"):
        parse_revolut_csv(io.StringIO(csv_text))


def test_rejects_missing_columns() -> None:
    with pytest.raises(ParseError, match="Missing required"):
        parse_revolut_csv(io.StringIO("Foo,Bar\n1,2\n"))


def test_rejects_empty() -> None:
    with pytest.raises(ParseError):
        parse_revolut_csv(io.StringIO(""))
