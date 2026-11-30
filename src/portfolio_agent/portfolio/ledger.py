"""Replay normalised transactions into positions, FIFO tax lots, realised P&L, cash and income.

Conventions
-----------
* Cost basis is the cash actually paid (`Total Amount`), so commissions are included.
  Any gap between `Total Amount` and `quantity × price` above half a cent is recorded
  as an implicit trade fee.
* Realised P&L uses FIFO lots. The running weighted-average cost (what the Revolut app shows)
  is also tracked, for display only.
* Base-currency values convert each trade at *its own* FX rate, so realised and unrealised base
  P&L include the FX effect. When a rate is missing, base values are None and the reason is
  given in a warning. They never default to a made-up rate.
* STOCK SPLIT rows are read as "quantity = shares added" (negative for reverse splits).
  This was confirmed on a real export: a 10-for-1 split showed +9× the prior holding.
  Lot quantities are scaled pro rata and total cost is unchanged. A ratio that isn't a round number
  gets a warning.
* A sell within DUST_SHARES of the full holding closes the whole position.
* DIVIDEND TAX rows are treated as withholding (they reduce dividend income).
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

from portfolio_agent.models import (
    ZERO,
    CashFlow,
    ClosedLot,
    Lot,
    Portfolio,
    Position,
    SplitRecord,
    Transaction,
    TxType,
    Warning_,
)

_FEE_TOLERANCE = Decimal("0.005")
DUST_SHARES = Decimal("0.00001")  # fractional-share residue left by "sell all" orders


def apply_ticker_renames(transactions: Iterable[Transaction], renames: dict[str, str]) -> list[Transaction]:
    """Rewrite old tickers to new ones so a position's history continues across a ticker change.

    Revolut statements have no row for a ticker change: the shares are bought under the old
    symbol and later sold under the new one.
    """
    m = {k.upper(): v.upper() for k, v in renames.items()}
    return [t.model_copy(update={"ticker": m[t.ticker]}) if t.ticker in m else t for t in transactions]


def _to_base(amount: Decimal, fx: Decimal | None) -> Decimal | None:
    return None if fx is None else amount / fx


def _add_opt(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    return None if a is None or b is None else a + b


def build_portfolio(
    transactions: Iterable[Transaction],
    base_currency: str = "EUR",
    initial_warnings: Iterable[Warning_] = (),
) -> Portfolio:
    pf = Portfolio(base_currency=base_currency.upper(), warnings=list(initial_warnings))
    txs = sorted(transactions, key=lambda t: (t.timestamp, t.source_row or 0))
    pf.transaction_count = len(txs)

    def cash_add(ccy: str, amount: Decimal) -> None:
        pf.cash[ccy] = pf.cash.get(ccy, ZERO) + amount

    def position(tx: Transaction) -> Position:
        assert tx.ticker
        pos = pf.positions.get(tx.ticker)
        if pos is None:
            pos = Position(ticker=tx.ticker, currency=tx.currency)
            pf.positions[tx.ticker] = pos
        elif pos.currency != tx.currency and tx.type in (TxType.BUY, TxType.SELL):
            pf.warnings.append(Warning_(
                message=f"{tx.ticker}: trade currency {tx.currency} differs from position currency {pos.currency}",
                source_row=tx.source_row,
            ))
        return pos

    for tx in txs:
        if tx.type == TxType.BUY:
            _buy(pf, position(tx), tx)
            cash_add(tx.currency, -tx.amount)

        elif tx.type == TxType.SELL:
            _sell(pf, position(tx), tx)
            cash_add(tx.currency, tx.amount)

        elif tx.type in (TxType.DIVIDEND, TxType.DIVIDEND_TAX):
            sign = Decimal(1) if tx.type == TxType.DIVIDEND else Decimal(-1)
            amt = sign * tx.amount
            amt_base = _to_base(amt, tx.fx_rate)
            pf.cash_flows.append(CashFlow(timestamp=tx.timestamp, ticker=tx.ticker, currency=tx.currency,
                                          amount_local=amt, amount_base=amt_base, kind=tx.type))
            if tx.ticker:
                pos = position(tx)
                pos.dividends_local += amt
                pos.dividends_base = _add_opt(pos.dividends_base, amt_base)
            cash_add(tx.currency, amt)

        elif tx.type == TxType.FEE:
            amt = -tx.amount
            pf.cash_flows.append(CashFlow(timestamp=tx.timestamp, ticker=tx.ticker, currency=tx.currency,
                                          amount_local=amt, amount_base=_to_base(amt, tx.fx_rate), kind=tx.type))
            cash_add(tx.currency, amt)

        elif tx.type == TxType.CASH_TOP_UP:
            cash_add(tx.currency, tx.amount)

        elif tx.type == TxType.CASH_WITHDRAWAL:
            cash_add(tx.currency, -tx.amount)

        elif tx.type == TxType.STOCK_SPLIT:
            _split(pf, position(tx), tx)

        elif tx.type == TxType.SPINOFF:
            _spinoff(pf, tx)

        # TRANSFER (entity migrations) and OTHER have no ledger effect; OTHER was already
        # flagged by the parser.

        pf.as_of = tx.timestamp

    for ccy, bal in pf.cash.items():
        if bal < -_FEE_TOLERANCE:
            pf.warnings.append(Warning_(
                message=f"Negative {ccy} cash balance ({bal:.2f}): the statement may be partial or missing top-ups"
            ))
    return pf


def _buy(pf: Portfolio, pos: Position, tx: Transaction) -> None:
    qty = tx.quantity or ZERO
    if tx.price is not None:
        commission = tx.amount - qty * tx.price
        if commission > _FEE_TOLERANCE:
            pos.trade_fees_local += commission
    q_before = pos.quantity
    pos.avg_cost_wac_local = (pos.avg_cost_wac_local * q_before + tx.amount) / (q_before + qty)
    pos.lots.append(Lot(ticker=pos.ticker, currency=tx.currency, open_date=tx.timestamp, quantity=qty,
                        cost_local=tx.amount, cost_base=_to_base(tx.amount, tx.fx_rate)))


def _sell(pf: Portfolio, pos: Position, tx: Transaction) -> None:
    qty = tx.quantity or ZERO
    held = pos.quantity
    if tx.price is not None:
        commission = qty * tx.price - tx.amount
        if commission > _FEE_TOLERANCE:
            pos.trade_fees_local += commission

    oversold = False
    if held > 0 and abs(held - qty) <= DUST_SHARES:
        # Revolut "sell all" orders on fractional shares can leave residue (e.g. 0.00000089),
        # so treat this as a full close.
        match_qty = held
        proceeds_per_share = tx.amount / held
        if qty != held:
            pf.warnings.append(Warning_(
                message=f"{pos.ticker}: sell-all rounding of {abs(held - qty):f} shares; position fully closed",
                source_row=tx.source_row, info=True))
    elif qty > held:
        oversold = True
        match_qty = held
        proceeds_per_share = tx.amount / qty
        msg = f"{pos.ticker}: sell of {qty} exceeds holding of {held}; only {held} matched to lots."
        if held == 0:
            msg += " Bought before this statement starts? Export the full history or add an opening position."
            twins = [p.ticker for p in pf.open_positions()
                     if p.ticker != pos.ticker and abs(p.quantity - qty) <= DUST_SHARES]
            if twins:
                msg += (f" {', '.join(twins)} holds exactly this quantity, so this may be a spin-off from "
                        f"{twins[0]} (add a `revolut.corporate_actions` spinoff entry) or a ticker change "
                        f"(add `revolut.ticker_renames: {{{twins[0]}: {pos.ticker}}}`) in config.yaml.")
        pf.warnings.append(Warning_(message=msg, source_row=tx.source_row))
    else:
        match_qty = qty
        proceeds_per_share = tx.amount / qty if qty else ZERO
    remaining = match_qty
    # Whole order matched (normal or dust close) → exactly tx.amount; oversell → pro-rata share.
    proceeds_to_allocate = tx.amount if not oversold else proceeds_per_share * match_qty

    while remaining > 0 and pos.lots:
        lot = pos.lots[0]
        take = min(remaining, lot.quantity)
        last_chunk = take == remaining
        frac = take / lot.quantity
        # A fully consumed lot releases its exact cost; the last chunk takes the exact proceeds left,
        # so realised P&L adds up to the cent with no division residue.
        cost_local = lot.cost_local if take == lot.quantity else lot.cost_local * frac
        cost_base = (lot.cost_base if take == lot.quantity else lot.cost_base * frac) \
            if lot.cost_base is not None else None
        proceeds_local = proceeds_to_allocate if last_chunk else proceeds_per_share * take
        proceeds_to_allocate -= proceeds_local
        closed = ClosedLot(
            ticker=pos.ticker, currency=pos.currency, open_date=lot.open_date, close_date=tx.timestamp,
            quantity=take, cost_local=cost_local, proceeds_local=proceeds_local,
            cost_base=cost_base, proceeds_base=_to_base(proceeds_local, tx.fx_rate),
        )
        pf.closed_lots.append(closed)
        pos.realised_pnl_local += closed.pnl_local
        pos.realised_pnl_base = _add_opt(pos.realised_pnl_base, closed.pnl_base)

        if take == lot.quantity:
            pos.lots.pop(0)
        else:
            lot.quantity -= take
            lot.cost_local -= cost_local
            if lot.cost_base is not None and cost_base is not None:
                lot.cost_base -= cost_base
        remaining -= take

    if pos.quantity == 0:
        pos.avg_cost_wac_local = ZERO


def _spinoff(pf: Portfolio, tx: Transaction) -> None:
    """Create child lots from parent lots. Each child lot keeps its parent lot's open date, and
    `cost_fraction` of the parent's cost moves to the child. No cash moves."""
    assert tx.ticker and tx.parent_ticker
    parent = pf.positions.get(tx.parent_ticker)
    if parent is None or parent.quantity <= 0:
        pf.warnings.append(Warning_(
            message=f"Spin-off {tx.parent_ticker} → {tx.ticker} on {tx.timestamp:%Y-%m-%d}: "
                    f"no {tx.parent_ticker} shares held then; ignored"))
        return
    ratio = tx.quantity or Decimal(1)
    f = tx.cost_fraction or ZERO
    child = pf.positions.setdefault(tx.ticker, Position(ticker=tx.ticker, currency=parent.currency))
    added = ZERO
    for lot in parent.lots:
        moved_local = lot.cost_local * f
        moved_base = lot.cost_base * f if lot.cost_base is not None else None
        child.lots.append(Lot(ticker=tx.ticker, currency=parent.currency, open_date=lot.open_date,
                              quantity=lot.quantity * ratio, cost_local=moved_local, cost_base=moved_base))
        lot.cost_local -= moved_local
        if lot.cost_base is not None and moved_base is not None:
            lot.cost_base -= moved_base
        added += lot.quantity * ratio
    child.lots.sort(key=lambda lt: lt.open_date)
    child.avg_cost_wac_local = child.cost_basis_local / child.quantity
    parent.avg_cost_wac_local *= (1 - f)
    pf.warnings.append(Warning_(
        info=True,
        message=f"Spin-off {tx.parent_ticker} → {tx.ticker} on {tx.timestamp:%Y-%m-%d}: received {added:f} "
                f"{tx.ticker}, {f:%} of cost basis moved (from config)"))


def _is_round_ratio(ratio: Decimal) -> bool:
    for r in (ratio, 1 / ratio):
        nearest = r.to_integral_value()
        if nearest >= 1 and abs(r - nearest) / nearest <= Decimal("0.001"):
            return True
    return False


def _split(pf: Portfolio, pos: Position, tx: Transaction) -> None:
    delta = tx.quantity or ZERO
    held = pos.quantity
    if held <= 0:
        pf.warnings.append(Warning_(
            message=f"{pos.ticker}: stock split but no shares held in this statement; ignored. "
                    "Bought before the statement starts? Export the full history or add an opening position.",
            source_row=tx.source_row))
        return
    new_total = held + delta
    if new_total <= 0:
        pf.warnings.append(Warning_(message=f"{pos.ticker}: split would leave {new_total} shares; ignored",
                                    source_row=tx.source_row))
        return
    ratio = new_total / held
    if not _is_round_ratio(ratio):
        pf.warnings.append(Warning_(
            message=f"{pos.ticker}: split ratio {ratio:.4f} is not a round number "
                    f"({held} → {new_total} shares). Earlier trades may be missing from the statement; "
                    "check the share count in the app.",
            source_row=tx.source_row))
    for lot in pos.lots:
        lot.quantity *= ratio
    pos.avg_cost_wac_local /= ratio
    pf.splits.append(SplitRecord(ticker=pos.ticker, timestamp=tx.timestamp, ratio=ratio))
