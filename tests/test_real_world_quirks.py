"""Quirks found in a real Revolut export, reproduced with synthetic tickers and amounts."""

from datetime import UTC, datetime
from decimal import Decimal

from conftest import FIXTURES, approx

from portfolio_agent.ingest import load_transactions
from portfolio_agent.models import Transaction, TxType
from portfolio_agent.portfolio.ledger import apply_ticker_renames, build_portfolio

CSV = str(FIXTURES / "revolut_statement_fractional.csv")
OPENING = str(FIXTURES / "opening_positions.yaml")


def _load(*paths: str, renames: dict[str, str] | None = None):
    txs, warns = [], []
    for p in paths:
        r = load_transactions(p)
        txs += r.transactions
        warns += r.warnings
    if renames:
        txs = apply_ticker_renames(txs, renames)
    return build_portfolio(txs, "EUR", initial_warnings=warns)


def test_microsecond_timestamps_and_fractional_quantities() -> None:
    res = load_transactions(CSV)
    assert res.warnings == []
    top_up = next(t for t in res.transactions if t.type == TxType.CASH_TOP_UP)
    assert top_up.timestamp == datetime(2025, 3, 3, 4, 50, 34, 276637, tzinfo=UTC)
    assert res.transactions[0] == top_up  # rows are sorted by time, not by file order
    buy = next(t for t in res.transactions if t.ticker == "ZZZA")
    assert buy.quantity == Decimal("1.81193789")


def test_sell_all_with_fractional_dust_closes_position() -> None:
    pf = _load(CSV)
    zzza = pf.positions["ZZZA"]
    assert zzza.quantity == 0
    assert not zzza.lots  # no 0.00000089-share ghost lot left behind
    assert zzza.realised_pnl_local == Decimal("51.83")  # 451.83 − 400.00: full cost released
    assert approx(zzza.realised_pnl_base, "65.9270")  # 451.83/1.10 − 400/1.16 = 410.7545 − 344.8276


def test_buy_commission_detected_on_fractional_buy() -> None:
    pf = _load(CSV)
    # Buy: 400.00 − 1.81193789 × 220.00 = 1.3736642.  Sell: 1.811937 × 250.00 − 451.83 = 1.15425.
    assert approx(pf.positions["ZZZA"].trade_fees_local, "2.5279")


def test_missing_history_and_ticker_change_are_explained() -> None:
    pf = _load(CSV)
    msgs = " | ".join(w.message for w in pf.warnings)
    assert "ZZZF: stock split but no shares held" in msgs
    assert "ZZZF: sell of 3.2574085 exceeds holding of 0" in msgs
    # NEWT sells exactly the quantity OLDT holds, so a ticker change is suggested.
    assert "OLDT holds exactly this quantity" in msgs
    assert "ticker_renames: {OLDT: NEWT}" in msgs


def test_opening_positions_plus_renames_reconcile_everything() -> None:
    pf = _load(CSV, OPENING, renames={"OLDT": "NEWT"})
    assert [w.message for w in pf.warnings if not w.info] == []
    assert any("sell-all rounding" in w.message for w in pf.warnings if w.info)

    zzzf = pf.positions["ZZZF"]  # 0.32574085 pre-split + 2.93166765 = exactly 10×
    assert zzzf.quantity == 0
    assert zzzf.realised_pnl_local == Decimal("260.59") - Decimal("0.32574085") * 700

    newt = pf.positions["NEWT"]
    assert newt.quantity == 0
    assert newt.realised_pnl_local == Decimal("-150.80")
    assert "OLDT" not in pf.positions

    # Only the EUR ETF is still open.
    assert [p.ticker for p in pf.open_positions()] == ["ZETF"]
    assert pf.cash["EUR"] == 0


def _tx(day: int, type_: TxType, qty: str, amount: str = "0") -> Transaction:
    return Transaction(timestamp=datetime(2025, 1, day, tzinfo=UTC), type=type_, raw_type=str(type_),
                       ticker="X", quantity=Decimal(qty), price=None, amount=Decimal(amount),
                       currency="EUR", fx_rate=Decimal(1), source_row=day)


def test_non_round_split_ratio_warns() -> None:
    pf = build_portfolio([_tx(1, TxType.BUY, "1.01649276", "302"), _tx(2, TxType.STOCK_SPLIT, "69.58997313")])
    assert any("split ratio 69.4609 is not a round number" in w.message for w in pf.warnings)


def test_round_split_ratio_is_silent() -> None:
    pf = build_portfolio([_tx(1, TxType.CASH_TOP_UP, "0", "100"), _tx(2, TxType.BUY, "2", "100"),
                          _tx(3, TxType.STOCK_SPLIT, "18")])
    assert pf.positions["X"].quantity == 20
    assert pf.warnings == []


def test_spinoff_keeps_parent_and_creates_child_lot() -> None:
    from portfolio_agent.portfolio.corporate_actions import SpinOff, corporate_action_transactions

    txs = list(load_transactions(CSV).transactions)
    txs += corporate_action_transactions(
        [SpinOff(parent="OLDT", child="NEWT", date="2025-03-20", ratio=1, cost_fraction=Decimal("0.2"))], {})
    pf = build_portfolio(txs, "EUR")
    assert not any("NEWT" in w.message for w in pf.warnings if not w.info)

    parent = pf.positions["OLDT"]  # still held: a spin-off is not a sale
    assert parent.quantity == Decimal("5.86029067")
    assert parent.cost_basis_local == Decimal(200)  # 250 × (1 − 0.2)
    assert approx(parent.cost_basis_base, "173.9130")  # 250/1.15 × 0.8

    child = pf.positions["NEWT"]  # received 1:1, then sold for 99.20
    assert child.quantity == 0
    assert child.realised_pnl_local == Decimal("49.20")  # 99.20 − 50 moved cost
    closed = [c for c in pf.closed_lots if c.ticker == "NEWT"]
    assert closed[0].open_date == parent.lots[0].open_date  # holding period carried over from parent
    # Economic total is unchanged by the cost split.
    assert parent.cost_basis_local + closed[0].cost_local == Decimal(250)


def test_spinoff_default_zero_cost_and_missing_parent_warns() -> None:
    from portfolio_agent.portfolio.corporate_actions import SpinOff, corporate_action_transactions

    txs = list(load_transactions(CSV).transactions)
    txs += corporate_action_transactions([SpinOff(parent="OLDT", child="NEWT", date="2025-03-20")], {})
    txs += corporate_action_transactions([SpinOff(parent="NOPE", child="KID", date="2025-03-20")], {})
    pf = build_portfolio(txs, "EUR")
    assert pf.positions["OLDT"].cost_basis_local == Decimal(250)
    assert pf.positions["NEWT"].realised_pnl_local == Decimal("99.20")
    assert any("no NOPE shares held" in w.message for w in pf.warnings)
