"""Ledger maths checked against hand-calculated values.

Fixture history (EUR base, FX = USD per EUR):
  top-up 3000 USD
  BUY  10 AAPL @100 = 1000 USD @1.10 → 909.0909 EUR
  BUY  10 AAPL @120 = 1200 USD @1.08 → 1111.1111 EUR
  BUY   2 MSFT @400 =  800 USD @1.08 →  740.7407 EUR
  SELL 15 AAPL @130 = 1950 USD @1.07 → 1822.4299 EUR
     FIFO: 10 from lot 1 (1000 / 909.0909) + 5 from lot 2 (600 / 555.5556)
     realised = 1950 − 1600 = 350 USD;  1822.4299 − 1464.6465 = 357.7834 EUR
  DIVIDEND MSFT 1.50 USD @1.08 → 1.3889 EUR
  CUSTODY FEE 0.12 USD
  SPLIT MSFT +2 shares (2 → 4)
  withdrawal 500 USD
"""

from datetime import UTC, datetime
from decimal import Decimal

from conftest import approx

from portfolio_agent.ingest.revolut_csv import parse_revolut_csv
from portfolio_agent.models import Transaction, TxType
from portfolio_agent.portfolio.ledger import build_portfolio


def _pf(path):
    res = parse_revolut_csv(path, base_currency="EUR")
    return build_portfolio(res.transactions, "EUR", initial_warnings=res.warnings)


def test_positions_after_fifo_sell(v2_csv) -> None:
    pf = _pf(v2_csv)
    aapl = pf.positions["AAPL"]
    assert aapl.quantity == Decimal(5)
    assert len(aapl.lots) == 1
    assert aapl.cost_basis_local == Decimal(600)
    assert approx(aapl.cost_basis_base, "555.5556")
    assert aapl.avg_cost_fifo_local == Decimal(120)
    # Revolut-style weighted average: (1000 + 1200) / 20, unchanged by the sell.
    assert aapl.avg_cost_wac_local == Decimal(110)


def test_realised_pnl_local_and_base(v2_csv) -> None:
    pf = _pf(v2_csv)
    aapl = pf.positions["AAPL"]
    assert aapl.realised_pnl_local == Decimal(350)
    assert approx(aapl.realised_pnl_base, "357.7834")
    assert len(pf.closed_lots) == 2
    first, second = pf.closed_lots
    assert (first.quantity, first.cost_local, first.proceeds_local) == (Decimal(10), Decimal(1000), Decimal(1300))
    assert (second.quantity, second.cost_local, second.proceeds_local) == (Decimal(5), Decimal(600), Decimal(650))
    assert first.holding_days == 89


def test_split_scales_quantity_not_cost(v2_csv) -> None:
    msft = _pf(v2_csv).positions["MSFT"]
    assert msft.quantity == Decimal(4)
    assert msft.cost_basis_local == Decimal(800)
    assert msft.avg_cost_fifo_local == Decimal(200)
    assert msft.avg_cost_wac_local == Decimal(200)
    assert approx(msft.cost_basis_base, "740.7407")


def test_dividends_fees_cash(v2_csv) -> None:
    pf = _pf(v2_csv)
    msft = pf.positions["MSFT"]
    assert msft.dividends_local == Decimal("1.50")
    assert approx(msft.dividends_base, "1.3889")
    assert pf.total_fees_local == {"USD": Decimal("0.12")}
    # 3000 − 1000 − 1200 − 800 + 1950 + 1.50 − 0.12 − 500
    assert pf.cash == {"USD": Decimal("1451.38")}
    assert pf.warnings == []


def test_legacy_file_gives_same_portfolio(v2_csv, legacy_csv) -> None:
    a, b = _pf(v2_csv), _pf(legacy_csv)
    assert a.cash == b.cash
    for t in ("AAPL", "MSFT"):
        assert a.positions[t].quantity == b.positions[t].quantity
        assert a.positions[t].cost_basis_base == b.positions[t].cost_basis_base
        assert a.positions[t].realised_pnl_base == b.positions[t].realised_pnl_base


def _tx(day: int, type_: TxType, ticker: str | None = "X", qty: str | None = None, price: str | None = None,
        amount: str = "0", fx: str | None = "1.10") -> Transaction:
    return Transaction(
        timestamp=datetime(2024, 1, day, tzinfo=UTC), type=type_, raw_type=str(type_), ticker=ticker,
        quantity=Decimal(qty) if qty else None, price=Decimal(price) if price else None,
        amount=Decimal(amount), currency="USD", fx_rate=Decimal(fx) if fx else None, source_row=day,
    )


def test_implicit_commission_is_a_fee() -> None:
    pf = build_portfolio([
        _tx(1, TxType.BUY, qty="10", price="10", amount="101"),   # paid 1.00 above qty × price
        _tx(2, TxType.SELL, qty="10", price="12", amount="119"),  # received 1.00 below
    ])
    x = pf.positions["X"]
    assert x.trade_fees_local == Decimal(2)
    assert x.realised_pnl_local == Decimal(18)  # 119 − 101, so fees are inside P&L
    assert pf.total_fees_local == {"USD": Decimal(2)}


def test_oversell_warns_and_matches_only_held() -> None:
    pf = build_portfolio([
        _tx(1, TxType.BUY, qty="5", price="10", amount="50"),
        _tx(2, TxType.SELL, qty="8", price="10", amount="80"),
    ])
    assert pf.positions["X"].quantity == 0
    assert sum(cl.quantity for cl in pf.closed_lots) == Decimal(5)
    assert pf.positions["X"].realised_pnl_local == Decimal(0)  # 5 × 10 proceeds − 50 cost
    assert any("exceeds holding" in w.message for w in pf.warnings)


def test_missing_fx_propagates_none_not_guess() -> None:
    pf = build_portfolio([
        _tx(1, TxType.CASH_TOP_UP, ticker=None, amount="100"),
        _tx(2, TxType.BUY, qty="1", price="50", amount="50", fx=None),
        _tx(3, TxType.BUY, qty="1", price="50", amount="50"),
    ])
    x = pf.positions["X"]
    assert x.cost_basis_local == Decimal(100)
    assert x.cost_basis_base is None


def test_reverse_split() -> None:
    pf = build_portfolio([
        _tx(1, TxType.BUY, qty="10", price="5", amount="50"),
        _tx(2, TxType.STOCK_SPLIT, qty="-8"),  # 1-for-5 reverse split: 10 → 2
    ])
    x = pf.positions["X"]
    assert x.quantity == Decimal(2)
    assert x.cost_basis_local == Decimal(50)
    assert x.avg_cost_fifo_local == Decimal(25)


def test_dividend_withholding_reduces_income() -> None:
    pf = build_portfolio([
        _tx(1, TxType.BUY, qty="1", price="10", amount="10"),
        _tx(2, TxType.DIVIDEND, amount="1.00"),
        _tx(3, TxType.DIVIDEND_TAX, amount="0.15"),
    ])
    assert pf.positions["X"].dividends_local == Decimal("0.85")


def test_negative_cash_warns() -> None:
    pf = build_portfolio([_tx(1, TxType.BUY, qty="1", price="10", amount="10")])
    assert any("Negative USD cash" in w.message for w in pf.warnings)
