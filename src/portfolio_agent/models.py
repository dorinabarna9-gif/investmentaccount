"""Internal domain model. All money values use Decimal; nothing is rounded until display."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, computed_field

ZERO = Decimal(0)


class TxType(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    DIVIDEND = "DIVIDEND"
    DIVIDEND_TAX = "DIVIDEND_TAX"  # withholding tax / corrections
    CASH_TOP_UP = "CASH_TOP_UP"
    CASH_WITHDRAWAL = "CASH_WITHDRAWAL"
    FEE = "FEE"  # custody fee and other account-level fees
    STOCK_SPLIT = "STOCK_SPLIT"
    TRANSFER = "TRANSFER"
    SPINOFF = "SPINOFF"  # synthetic, from config corporate_actions (Revolut has no row for it)
    OTHER = "OTHER"


class Transaction(BaseModel):
    """One normalised statement row.

    `amount` is always non-negative. Its direction is given by `type`.
    `fx_rate` uses the *quote-per-base* convention: units of `currency` per 1 unit of
    base currency (for EUR base and USD trades: USD per EUR, e.g. 1.08). If the trade is
    already in the base currency the rate is 1.
    """

    model_config = ConfigDict(frozen=True)

    timestamp: datetime
    type: TxType
    raw_type: str
    ticker: str | None = None
    quantity: Decimal | None = None
    price: Decimal | None = None
    amount: Decimal = ZERO
    currency: str
    fx_rate: Decimal | None = None
    source: str = "unknown"
    source_row: int | None = None
    # SPINOFF only: `ticker` is the new company, `parent_ticker` the one held; `quantity` is
    # child shares per parent share; `cost_fraction` is the share of parent cost moved to the child.
    parent_ticker: str | None = None
    cost_fraction: Decimal | None = None


class Lot(BaseModel):
    """An open FIFO tax lot."""

    ticker: str
    currency: str
    open_date: datetime
    quantity: Decimal
    cost_local: Decimal  # total cost of the remaining quantity, in trade currency
    cost_base: Decimal | None  # total cost in base currency at trade-date FX; None if FX unknown

    @computed_field  # type: ignore[prop-decorator]
    @property
    def cost_per_share_local(self) -> Decimal:
        return self.cost_local / self.quantity if self.quantity else ZERO


class ClosedLot(BaseModel):
    """A (partial) lot closed by a sale: the source of realised P&L."""

    ticker: str
    currency: str
    open_date: datetime
    close_date: datetime
    quantity: Decimal
    cost_local: Decimal
    proceeds_local: Decimal
    cost_base: Decimal | None
    proceeds_base: Decimal | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def pnl_local(self) -> Decimal:
        return self.proceeds_local - self.cost_local

    @computed_field  # type: ignore[prop-decorator]
    @property
    def pnl_base(self) -> Decimal | None:
        if self.cost_base is None or self.proceeds_base is None:
            return None
        return self.proceeds_base - self.cost_base

    @computed_field  # type: ignore[prop-decorator]
    @property
    def holding_days(self) -> int:
        return (self.close_date - self.open_date).days


class CashFlow(BaseModel):
    """A dividend, withholding-tax, or fee event."""

    timestamp: datetime
    ticker: str | None
    currency: str
    amount_local: Decimal  # signed: dividends +, taxes/fees −
    amount_base: Decimal | None
    kind: TxType


class Position(BaseModel):
    ticker: str
    currency: str
    lots: list[Lot] = Field(default_factory=list)
    realised_pnl_local: Decimal = ZERO
    realised_pnl_base: Decimal | None = ZERO
    dividends_local: Decimal = ZERO
    dividends_base: Decimal | None = ZERO
    trade_fees_local: Decimal = ZERO  # implicit commissions found in trade totals
    # Running weighted-average cost per share: the figure the Revolut app displays.
    avg_cost_wac_local: Decimal = ZERO

    @computed_field  # type: ignore[prop-decorator]
    @property
    def quantity(self) -> Decimal:
        return sum((lot.quantity for lot in self.lots), ZERO)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def cost_basis_local(self) -> Decimal:
        return sum((lot.cost_local for lot in self.lots), ZERO)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def cost_basis_base(self) -> Decimal | None:
        if any(lot.cost_base is None for lot in self.lots):
            return None
        return sum((lot.cost_base for lot in self.lots if lot.cost_base is not None), ZERO)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def avg_cost_fifo_local(self) -> Decimal:
        q = self.quantity
        return self.cost_basis_local / q if q else ZERO

    @property
    def is_open(self) -> bool:
        return self.quantity > 0


class Warning_(BaseModel):
    """A non-fatal issue found while parsing or building the ledger."""

    message: str
    source_row: int | None = None
    info: bool = False  # True = handled automatically, shown as a note rather than a warning


class SplitRecord(BaseModel):
    ticker: str
    timestamp: datetime
    ratio: Decimal  # new shares per old share


class Portfolio(BaseModel):
    base_currency: str
    positions: dict[str, Position] = Field(default_factory=dict)
    splits: list[SplitRecord] = Field(default_factory=list)
    closed_lots: list[ClosedLot] = Field(default_factory=list)
    cash: dict[str, Decimal] = Field(default_factory=dict)
    cash_flows: list[CashFlow] = Field(default_factory=list)
    warnings: list[Warning_] = Field(default_factory=list)
    as_of: datetime | None = None
    transaction_count: int = 0

    def open_positions(self) -> list[Position]:
        return sorted((p for p in self.positions.values() if p.is_open), key=lambda p: p.ticker)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_fees_local(self) -> dict[str, Decimal]:
        """Account-level fees plus implicit trade commissions, by currency (positive numbers)."""
        out: dict[str, Decimal] = {}
        for cf in self.cash_flows:
            if cf.kind == TxType.FEE:
                out[cf.currency] = out.get(cf.currency, ZERO) - cf.amount_local
        for p in self.positions.values():
            if p.trade_fees_local:
                out[p.currency] = out.get(p.currency, ZERO) + p.trade_fees_local
        return out
