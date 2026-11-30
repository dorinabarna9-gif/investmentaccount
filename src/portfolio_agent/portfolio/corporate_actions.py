"""Corporate actions that Revolut statements leave out (spin-offs), declared in config.yaml.

    revolut:
      corporate_actions:
        - type: spinoff
          parent: ABC           # what you held
          child: XYZ            # what you received
          date: 2026-04-20      # distribution date
          ratio: 1              # child shares per parent share
          cost_fraction: 0      # share of the parent's cost basis moved to the child (0–1)

`cost_fraction` is a tax-basis question. The issuer publishes a US figure on IRS Form 8937, but
your country of residence may use a different rule. With 0, the child gets zero cost and its whole
sale price shows as a gain, while the parent keeps its full cost. Total P&L is the same either way.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from portfolio_agent.ingest.common import parse_timestamp
from portfolio_agent.models import Transaction, TxType


class SpinOff(BaseModel):
    type: Literal["spinoff"] = "spinoff"
    parent: str
    child: str
    date: date
    ratio: Decimal = Field(default=Decimal(1), gt=0)
    cost_fraction: Decimal = Field(default=Decimal(0), ge=0, le=1)


def corporate_action_transactions(actions: list[SpinOff], currency_of: dict[str, str]) -> list[Transaction]:
    """Turn configured actions into synthetic transactions the ledger can replay in date order."""
    out = []
    for a in actions:
        parent = a.parent.upper()
        out.append(Transaction(
            timestamp=parse_timestamp(a.date), type=TxType.SPINOFF, raw_type="SPINOFF (config)",
            ticker=a.child.upper(), parent_ticker=parent, quantity=a.ratio, cost_fraction=a.cost_fraction,
            currency=currency_of.get(parent, "USD"), fx_rate=None, source="config.yaml",
        ))
    return out
