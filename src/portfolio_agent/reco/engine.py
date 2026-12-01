"""Deterministic recommendation engine: explicit risk rules first, then a transparent signal score.

Nothing here calls a model or guesses. Every reason carries the number that triggered it, and a missing
input becomes a data gap that lowers confidence instead of being filled in. Rule alerts (concentration,
stop-loss, excluded names) decide the action; the signal score only nudges Hold towards Buy more or Trim.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import Literal

from portfolio_agent.config import AppConfig

Action = Literal["Buy more", "Hold", "Trim", "Sell"]
Confidence = Literal["low", "medium", "high"]
Severity = Literal["info", "warn", "alert"]


@dataclass
class PositionFacts:
    """Everything the rules look at for one holding. Fractions: 0.2 = 20%. None = not available."""

    ticker: str
    symbol: str | None = None                 # provider symbol, so the log can be matched to archived prices
    is_etf: bool = False
    sector: str | None = None
    weight: float | None = None
    sector_weight: float | None = None
    pnl_vs_cost: float | None = None          # price / average cost - 1, in the position's own currency
    from_20d_high: float | None = None
    last_move: float | None = None            # latest session vs the one before
    volume_ratio: float | None = None
    rsi14: float | None = None
    trend: str | None = None
    ret_3m: float | None = None
    price: float | None = None
    price_as_of: date | None = None
    price_stale: bool = True
    next_earnings: date | None = None
    news_sentiment: str | None = None         # from the cited Phase 3 summary, when requested
    tax_notes: list[str] = field(default_factory=list)


@dataclass
class Flag:
    rule: str
    severity: Severity
    detail: str


@dataclass
class Recommendation:
    ticker: str
    action: Action
    confidence: Confidence
    reasons: list[str]
    flags: list[Flag]
    data_gaps: list[str]
    facts: PositionFacts
    score: float
    generated_at: datetime

    def to_dict(self) -> dict:
        d = asdict(self)
        d["generated_at"] = self.generated_at.isoformat()
        d["facts"]["price_as_of"] = str(self.facts.price_as_of) if self.facts.price_as_of else None
        d["facts"]["next_earnings"] = str(self.facts.next_earnings) if self.facts.next_earnings else None
        return d


def _p(v: float, places: int = 1) -> str:
    return f"{v * 100:+.{places}f}%"


def _rules(f: PositionFacts, cfg: AppConfig, today: date) -> list[Flag]:
    r, flags = cfg.risk, []
    prof = cfg.profile

    if f.ticker in {t.upper() for t in prof.excluded_tickers} or (f.sector and f.sector in prof.excluded_sectors):
        flags.append(Flag("excluded", "alert", "Excluded by your profile (excluded_tickers / excluded_sectors)"))

    cap = r.max_etf_weight if f.is_etf else r.max_position_weight
    if f.weight is not None and cap is not None and f.weight > cap:
        flags.append(Flag("max_weight", "alert", f"Weight {f.weight * 100:.1f}% is above your {cap * 100:.0f}% "
                          f"limit for a single {'ETF' if f.is_etf else 'stock'}"))
    if f.sector_weight is not None and f.sector_weight > r.max_sector_weight:
        flags.append(Flag("max_sector", "warn", f"Sector {f.sector} is {f.sector_weight * 100:.1f}% of the "
                          f"portfolio, above your {r.max_sector_weight * 100:.0f}% limit"))

    if f.pnl_vs_cost is not None:
        if f.pnl_vs_cost <= r.stop_loss_from_cost:
            flags.append(Flag("stop_loss", "alert", f"{_p(f.pnl_vs_cost)} vs your cost; your stop-loss level is "
                              f"{_p(r.stop_loss_from_cost, 0)}"))
        elif f.pnl_vs_cost <= r.review_drawdown_from_cost:
            flags.append(Flag("review_cost", "warn", f"{_p(f.pnl_vs_cost)} vs your cost (review level "
                              f"{_p(r.review_drawdown_from_cost, 0)})"))
    if f.from_20d_high is not None and f.from_20d_high <= r.review_drawdown_from_20d_high:
        flags.append(Flag("review_20d_high", "warn", f"{_p(f.from_20d_high)} from the 20-day high (review level "
                          f"{_p(r.review_drawdown_from_20d_high, 0)})"))
    if f.last_move is not None and abs(f.last_move) >= r.intraday_move_alert:
        flags.append(Flag("big_move", "info", f"Latest session move {_p(f.last_move)}"))
    if f.volume_ratio is not None and f.volume_ratio >= r.volume_spike_multiple:
        flags.append(Flag("volume_spike", "info", f"Volume {f.volume_ratio:.1f}x its 20-day average"))
    if f.next_earnings is not None:
        days = (f.next_earnings - today).days
        if 0 <= days <= r.earnings_warning_days:
            flags.append(Flag("earnings_soon", "warn", f"Earnings on {f.next_earnings} ({days} day(s) away)"))
    return flags


def _score(f: PositionFacts) -> tuple[float, list[str]]:
    """Signal score in roughly [-4, +4] with the reason behind each step. Technicals plus news tone only."""
    s, why = 0.0, []
    if f.trend and f.trend.startswith("uptrend"):
        s += 1
        why.append(f"Trend: {f.trend}")
    elif f.trend and f.trend.startswith("downtrend"):
        s -= 1
        why.append(f"Trend: {f.trend}")
    if f.rsi14 is not None:
        if f.rsi14 >= 75:
            s -= 1
            why.append(f"RSI {f.rsi14:.0f}: overbought")
        elif f.rsi14 <= 30:
            s += 0.5
            why.append(f"RSI {f.rsi14:.0f}: oversold")
    if f.ret_3m is not None and abs(f.ret_3m) >= 0.10:
        s += 1 if f.ret_3m > 0 else -1
        why.append(f"3-month return {_p(f.ret_3m)}")
    if f.news_sentiment in ("positive", "negative"):
        s += 0.5 if f.news_sentiment == "positive" else -0.5
        why.append(f"News tone: {f.news_sentiment} (opinion, see cited items)")
    return s, why


def recommend(f: PositionFacts, cfg: AppConfig, now: datetime | None = None) -> Recommendation:
    now = now or datetime.now(UTC)
    today = now.date()
    gaps: list[str] = []
    if f.price is None:
        gaps.append("no price")
    elif f.price_stale:
        gaps.append(f"price is stale (as of {f.price_as_of})")
    if f.weight is None:
        gaps.append("weight unknown (a price or FX rate is missing)")
    if f.pnl_vs_cost is None:
        gaps.append("gain/loss vs cost unknown")
    if f.trend is None:
        gaps.append("no technicals (too little history)")

    flags = _rules(f, cfg, today)
    score, score_why = _score(f)
    alerts = [x for x in flags if x.severity == "alert"]
    warns = [x for x in flags if x.severity == "warn"]
    by_rule = {x.rule: x for x in flags}

    reasons: list[str] = []
    action: Action = "Hold"
    confidence: Confidence = "medium"

    if "excluded" in by_rule:
        action, confidence = "Sell", "high"
    elif "stop_loss" in by_rule:
        action, confidence = "Sell", "medium" if "max_weight" not in by_rule else "high"
    elif "max_weight" in by_rule:
        action, confidence = "Trim", "high"
    elif score <= -2:
        action, confidence = "Trim", "low"
    elif (score >= 2 and not alerts and not warns and not gaps
          and (f.weight is None or f.weight < 0.5 * (cfg.risk.max_etf_weight if f.is_etf and cfg.risk.max_etf_weight
                                                     else cfg.risk.max_position_weight))):
        action, confidence = "Buy more", "low"
    else:
        confidence = "medium" if (warns or score_why) else "low"

    if action == "Hold" and not (alerts or warns or score_why):
        reasons.append("No rule triggered and no clear signal either way")
    reasons += [f"[{x.severity}] {x.detail}" for x in flags if x.severity != "info"]
    reasons += score_why
    reasons += [f"[info] {x.detail}" for x in flags if x.severity == "info"]
    if action == "Hold" and "earnings_soon" in by_rule:
        reasons.append("Earnings are close: adding before the report adds event risk")
    if gaps and confidence != "low":
        confidence = "low" if len(gaps) > 1 or action == "Buy more" else "medium"
    if gaps and action in ("Trim", "Sell") and not alerts:
        confidence = "low"
    return Recommendation(ticker=f.ticker, action=action, confidence=confidence, reasons=reasons, flags=flags,
                          data_gaps=gaps, facts=f, score=score, generated_at=now)
