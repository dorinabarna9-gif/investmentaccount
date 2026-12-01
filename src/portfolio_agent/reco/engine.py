"""Flags and context for each holding. This module never decides an action.

A long-term investor's decision comes from a thesis review (`reco.review`). Here we only:
* raise **review flags**: the holding needs a full thesis review (outside your mandate, above your weight
  limit, a large drawdown from its 52-week high, a sector above its limit). A flag says "look at this now",
  never "sell this";
* collect **context**: price behaviour (trend, RSI, returns, last move, volume, earnings date) that the
  review may read but that can never justify an action on its own.

Drawdown versus *your purchase price* is shown in the P&L only. It is not information about future returns,
so it raises no flag and is not passed to the review.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Literal

from portfolio_agent.config import AppConfig

Action = Literal["Buy more", "Hold", "Trim", "Sell"]
Confidence = Literal["low", "medium", "high"]
FlagKind = Literal["review", "info"]


@dataclass
class PositionFacts:
    """What we know about one holding. Fractions: 0.2 = 20%. None = not available."""

    ticker: str
    symbol: str | None = None                 # provider symbol, so the log can be matched to archived prices
    name: str | None = None
    is_etf: bool = False
    sector: str | None = None
    weight: float | None = None               # stays local unless llm.share_position_sizes is on
    sector_weight: float | None = None
    pnl_vs_cost: float | None = None          # display only: never a trigger, never sent to the model
    from_52w_high: float | None = None
    from_20d_high: float | None = None
    last_move: float | None = None
    volume_ratio: float | None = None
    rsi14: float | None = None
    trend: str | None = None
    ret_3m: float | None = None
    ret_1y: float | None = None
    price: float | None = None
    currency: str | None = None
    price_as_of: date | None = None
    price_stale: bool = True
    next_earnings: date | None = None
    tax_notes: list[str] = field(default_factory=list)


@dataclass
class Flag:
    rule: str
    kind: FlagKind
    detail: str


@dataclass
class Recommendation:
    """A holding's status. `action` is None unless a thesis review produced one."""

    ticker: str
    action: Action | None
    confidence: Confidence | None
    summary: str
    flags: list[Flag]
    notes: list[str]                          # guardrail notes, e.g. the concentration tradeoff
    data_gaps: list[str]
    facts: PositionFacts
    generated_at: datetime
    review: dict[str, Any] | None = None      # the full validated review, when one ran

    @property
    def needs_review(self) -> bool:
        return any(f.kind == "review" for f in self.flags)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["generated_at"] = self.generated_at.isoformat()
        d["facts"]["price_as_of"] = str(self.facts.price_as_of) if self.facts.price_as_of else None
        d["facts"]["next_earnings"] = str(self.facts.next_earnings) if self.facts.next_earnings else None
        return d


def _p(v: float, places: int = 1) -> str:
    return f"{v * 100:+.{places}f}%"


def review_flags(f: PositionFacts, cfg: AppConfig, today: date) -> list[Flag]:
    r, prof, flags = cfg.risk, cfg.profile, []
    if f.ticker in {t.upper() for t in prof.excluded_tickers} or (f.sector and f.sector in prof.excluded_sectors):
        flags.append(Flag("mandate", "review", "Outside your stated mandate (excluded_tickers / excluded_sectors)"))
    cap = r.max_etf_weight if f.is_etf else r.max_position_weight
    if f.weight is not None and cap is not None and f.weight > cap:
        flags.append(Flag("concentration", "review", f"Position is above your {cap * 100:.0f}% limit for a single "
                          f"{'ETF' if f.is_etf else 'stock'}"))
    if f.sector_weight is not None and f.sector_weight > r.max_sector_weight:
        flags.append(Flag("sector_concentration", "review", f"Sector {f.sector} is above your "
                          f"{r.max_sector_weight * 100:.0f}% sector limit"))
    if f.from_52w_high is not None and f.from_52w_high <= r.review_drawdown_from_high:
        flags.append(Flag("large_drawdown", "review", f"{_p(f.from_52w_high)} from its 52-week high (review level "
                          f"{_p(r.review_drawdown_from_high, 0)})"))
    if f.last_move is not None and abs(f.last_move) >= r.intraday_move_alert:
        flags.append(Flag("big_move", "info", f"Latest session move {_p(f.last_move)}"))
    if f.volume_ratio is not None and f.volume_ratio >= r.volume_spike_multiple:
        flags.append(Flag("volume_spike", "info", f"Volume {f.volume_ratio:.1f}x its 20-day average"))
    if f.next_earnings is not None and 0 <= (f.next_earnings - today).days <= r.earnings_warning_days:
        flags.append(Flag("earnings_soon", "info", f"Earnings on {f.next_earnings}"))
    return flags


def guardrail_notes(f: PositionFacts, flags: list[Flag], cfg: AppConfig) -> list[str]:
    notes = []
    rules = {x.rule for x in flags}
    if "concentration" in rules:
        notes.append(f"Consider trimming for concentration ({f.weight * 100:.1f}% of the portfolio). Tradeoff: a "
                     "smaller position lowers single-name risk but also your exposure to a thesis you may still "
                     "hold with conviction, and a sale may realise a taxable gain. This is a conversation, not "
                     "an automatic Trim.")
    if "mandate" in rules:
        notes.append("Outside your stated mandate: an exit is suggested for that reason alone (your preference, "
                     "not a market view) if the review agrees.")
    if "sector_concentration" in rules:
        notes.append(f"Sector {f.sector} is {f.sector_weight * 100:.1f}% of the portfolio: check whether these "
                     "holdings are really one bet.")
    return notes


def data_gaps(f: PositionFacts) -> list[str]:
    gaps = []
    if f.price is None:
        gaps.append("no price")
    elif f.price_stale:
        gaps.append(f"price is stale (as of {f.price_as_of})")
    if f.weight is None:
        gaps.append("weight unknown (a price or FX rate is missing)")
    return gaps


def assess_position(f: PositionFacts, cfg: AppConfig, now: datetime | None = None) -> Recommendation:
    """Flags, guardrail notes and gaps. No action: that needs a thesis review."""
    now = now or datetime.now(UTC)
    flags = review_flags(f, cfg, now.date())
    needs = any(x.kind == "review" for x in flags)
    summary = ("Review needed: " + "; ".join(x.detail for x in flags if x.kind == "review")) if needs else \
        "No review flag. No action needed unless a scheduled review says otherwise."
    return Recommendation(ticker=f.ticker, action=None, confidence=None, summary=summary, flags=flags,
                          notes=guardrail_notes(f, flags, cfg), data_gaps=data_gaps(f), facts=f, generated_at=now)
