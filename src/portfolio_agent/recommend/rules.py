"""Deterministic risk rules. They run before any model and the model cannot override them.

Each rule yields a `Flag`. A flag may *forbid adding* (`no_add`) or set a *baseline action*
(`baseline`) that stands unless the model, with cited evidence, argues for something equal or
more cautious. Thresholds come from `risk:` in config.yaml.
"""

from __future__ import annotations

from dataclasses import dataclass

from portfolio_agent.config import InvestorProfile, RiskRules
from portfolio_agent.recommend.facts import PositionFacts

# Ordered from most to least cautious about holding the position.
ACTIONS = ("Sell", "Trim", "Hold", "Buy more")


@dataclass
class Flag:
    code: str
    severity: str  # "alert" | "review" | "info"
    text: str
    no_add: bool = False
    baseline: str | None = None  # action this rule asks for: "Trim" | "Sell"


def _p(x: float, signed: bool = False) -> str:
    return f"{x * 100:+.1f}%" if signed else f"{x * 100:.1f}%"


def evaluate_rules(f: PositionFacts, r: RiskRules, profile: InvestorProfile) -> list[Flag]:
    flags: list[Flag] = []
    cap = r.max_etf_weight if f.is_etf else r.max_position_weight
    if f.weight is not None and cap is not None and f.weight > cap:
        sell_frac = (f.weight - cap) / (f.weight * (1 - cap))
        flags.append(Flag("over_position_cap", "alert",
                          f"Weight {_p(f.weight)} is above your {'ETF' if f.is_etf else 'single-stock'} limit of "
                          f"{_p(cap)}. Selling about {_p(sell_frac)} of the position would bring it back to the "
                          "limit (before any price moves)", no_add=True, baseline="Trim"))
    if f.sector and f.sector_weight is not None and f.sector_weight > r.max_sector_weight:
        flags.append(Flag("sector_cap", "alert",
                          f"Sector {f.sector} is {_p(f.sector_weight)} of the portfolio, above your {_p(r.max_sector_weight)} "
                          "limit", no_add=True))
    if f.currency_weight is not None and f.currency_weight > r.max_currency_weight:
        flags.append(Flag("currency_weight", "info",
                          f"{f.currency} exposure is {_p(f.currency_weight)}, above your {_p(r.max_currency_weight)} "
                          "warning level"))
    pnl = f.pnl_vs_cost_pct
    if pnl is not None:
        if pnl <= r.stop_loss_from_cost:
            flags.append(Flag("stop_loss", "alert",
                              f"Price is {_p(pnl, True)} versus your average cost, past your {_p(r.stop_loss_from_cost, True)} "
                              "stop-loss level", no_add=True, baseline="Sell"))
        elif pnl <= r.review_drawdown_from_cost:
            flags.append(Flag("review_cost_drawdown", "review",
                              f"Price is {_p(pnl, True)} versus your average cost (review level {_p(r.review_drawdown_from_cost, True)})"))
    if f.drawdown_20d_high is not None and f.drawdown_20d_high <= r.review_drawdown_from_20d_high:
        flags.append(Flag("review_20d_drawdown", "review",
                          f"Price is {_p(f.drawdown_20d_high, True)} below its 20-day high (review level "
                          f"{_p(r.review_drawdown_from_20d_high, True)})"))
    t = f.tech
    if t and t.change_1d is not None and abs(t.change_1d) >= r.intraday_move_alert:
        flags.append(Flag("big_move", "review", f"Last daily move was {_p(t.change_1d, True)} (alert level {_p(r.intraday_move_alert)})"))
    if t and t.volume_vs_20d is not None and t.volume_vs_20d >= r.volume_spike_multiple:
        flags.append(Flag("volume_spike", "review", f"Latest volume is {t.volume_vs_20d:.1f}x its 20-day average"))
    if f.next_earnings_days is not None and 0 <= f.next_earnings_days <= r.earnings_warning_days:
        flags.append(Flag("earnings_soon", "review", f"Earnings expected on {f.next_earnings} ({f.next_earnings_days} day(s) away)"))
    if f.ticker in profile.excluded_tickers or (f.sector and f.sector in profile.excluded_sectors):
        flags.append(Flag("excluded", "alert", "This holding is on your exclusion list", no_add=True))
    if f.price is None or f.price_stale:
        flags.append(Flag("data_quality", "alert",
                          "Price is missing or stale, so no recommendation is made until data refreshes", no_add=True))
    for n in f.tax_notes:
        flags.append(Flag("tax_timing", "info", n + " (potentially tax-relevant; not tax advice)"))
    return flags


def baseline_action(flags: list[Flag]) -> str:
    """Most cautious action any rule asks for; Hold if none do."""
    asked = [fl.baseline for fl in flags if fl.baseline]
    return min(asked, key=ACTIONS.index) if asked else "Hold"


def allowed_actions(flags: list[Flag]) -> list[str]:
    """Actions the model may choose. Rules can forbid adding and can set a floor of caution."""
    floor = baseline_action(flags)
    allowed = [a for a in ACTIONS if ACTIONS.index(a) <= ACTIONS.index(floor)] if floor != "Hold" else list(ACTIONS)
    if any(fl.no_add for fl in flags):
        allowed = [a for a in allowed if a != "Buy more"]
    return allowed
