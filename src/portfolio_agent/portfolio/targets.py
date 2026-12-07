"""Judging the portfolio against the investor profile: target progress, risk fit, stress and review flags.

Everything here is a monitor. The return target is an aspiration: a shortfall is never a reason to add risk,
and every limit breach is a *review* prompt, never a trade.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from portfolio_agent.portfolio.metrics import RiskMetrics
from portfolio_agent.portfolio.stress import ScenarioResult
from portfolio_agent.profile import InvestorProfile, Limits

Level = Literal["ok", "info", "review", "warning"]


@dataclass
class Finding:
    level: Level
    text: str


# --- 1. Progress against the aspiration ---------------------------------------------------------------

def target_progress(risk: RiskMetrics | None, target: tuple[float, float]) -> list[Finding]:
    """Compare the simulated 1-year and YTD return of today's holdings with the target range."""
    lo, hi = target
    if risk is None:
        return [Finding("info", "Target progress n/a: not enough price history for the current holdings.")]
    out: list[Finding] = []
    for label, r in (("Last 12 months", risk.returns.get("1Y")), ("Year to date", risk.returns.get("YTD"))):
        if r is None:
            continue
        pos = "below" if r < lo else "above" if r > hi else "inside"
        out.append(Finding("info", f"{label}: {r:+.1%} vs target {lo:.0%}-{hi:.0%} ({pos} the range)"))
    if out:
        out.append(Finding("info", "Simulated: today's holdings priced over the past year, in EUR. "
                                   "Not your realised return, and a benchmark to watch, not a goal to chase."))
    return out


# --- 2. Is the risk right for the target? -------------------------------------------------------------

def required_vol(target_return: float, rf: float, sharpe: float) -> float:
    """Annual volatility a portfolio needs for `target_return` if it earns `sharpe` per unit of risk."""
    return max(target_return - rf, 0.0) / sharpe


def risk_vs_target(risk: RiskMetrics | None, target: tuple[float, float], rf: float, limits: Limits) -> list[Finding]:
    if risk is None:
        return []
    lo, hi = target
    expected = rf + limits.assumed_sharpe * risk.volatility_ann
    base = (f"Volatility {risk.volatility_ann:.0%} implies about {expected:.0%} a year at an assumed Sharpe of "
            f"{limits.assumed_sharpe:g} (rough, not a forecast)")
    if expected < lo:
        return [Finding("info", f"Risk looks LOW for your target: {base}, below {lo:.0%}. Reaching it would need "
                                f"about {required_vol(lo, rf, limits.assumed_sharpe):.0%} volatility. The target is an "
                                "aspiration: no reason to add risk, but expect to land below it.")]
    if expected > hi:
        return [Finding("warning", f"Risk looks HIGH for your target: {base}, above {hi:.0%}. You carry more risk "
                                   "than the target needs.")]
    return [Finding("ok", f"Risk fits the target: {base}.")]


# --- 3. Downside vs the drawdown tolerance ------------------------------------------------------------

def downside_findings(results: list[ScenarioResult], risk: RiskMetrics | None, profile: InvestorProfile) -> list[Finding]:
    limit = profile.risk.max_drawdown
    warn_at = limit * profile.limits.stress_loss_buffer
    out: list[Finding] = []
    losses: list[tuple[str, float]] = []
    for r in results:
        if r.portfolio_return is None:
            out.append(Finding("info", f"{r.scenario.name}: n/a (no usable price history)"))
            continue
        loss = -r.portfolio_return
        losses.append((r.scenario.name, loss))
        notes = []
        if r.proxied:
            notes.append(f"{', '.join(r.proxied)} proxied by the index")
        if r.missing:
            notes.append(f"{', '.join(r.missing)} excluded, no data")
        if r.covered_weight < 0.999:
            notes.append(f"{r.covered_weight:.0%} of the portfolio covered")
        out.append(Finding("info", f"{r.scenario.name}: {r.portfolio_return:+.1%}" + (f" ({'; '.join(notes)})" if notes else "")))
    if risk is not None:
        losses.append(("worst fall in the last year (simulated)", -risk.max_drawdown))
        out.append(Finding("info", f"Worst peak-to-trough fall in the last year: {risk.max_drawdown:+.1%}"))
    if not losses:
        return out
    name, worst = max(losses, key=lambda x: x[1])
    flag = profile.risk.alert_if_estimated_downside_exceeds_limit
    if worst > limit and flag:
        out.insert(0, Finding("warning", f"Plausible downside could EXCEED your {limit:.0%} tolerance: "
                                         f"{worst:.0%} in {name}."))
    elif worst >= warn_at and flag:
        out.insert(0, Finding("review", f"Plausible downside is close to your {limit:.0%} tolerance: "
                                        f"{worst:.0%} in {name}."))
    else:
        out.insert(0, Finding("ok", f"Worst plausible downside {worst:.0%} ({name}) is inside your {limit:.0%} tolerance."))
    return out


# --- 4. Concentration and size flags (reviews, not trades) --------------------------------------------

def review_flags(weights: Mapping[str, float], values_base: Mapping[str, float], is_etf: Mapping[str, bool],
                 sector_weights: Mapping[str, float], currency_weights: Mapping[str, float],
                 limits: Limits) -> list[Finding]:
    out: list[Finding] = []
    for t, w in sorted(weights.items(), key=lambda kv: -kv[1]):
        cap = limits.max_etf_weight if is_etf.get(t) else limits.max_position_weight
        if cap is not None and w > cap:
            out.append(Finding("review", f"{t} is {w:.0%} of the portfolio (limit {cap:.0%}): worth a review of "
                                         "the thesis and sizing. Not a sell signal."))
    small = sorted((t for t, v in values_base.items() if v < limits.min_position_eur), key=lambda t: values_base[t])
    if small:
        out.append(Finding("review", f"{len(small)} of {len(values_base)} positions are under "
                                     f"{limits.min_position_eur:,.0f} EUR ({', '.join(small)}). Positions this small "
                                     "barely move the result; worth deciding which earn their place."))
    for label, w in sector_weights.items():
        if w > limits.max_sector_weight and not label.startswith(("ETF", "Unknown")):
            out.append(Finding("review", f"Sector {label} is {w:.0%} (limit {limits.max_sector_weight:.0%}). "
                                         "A tech/AI tilt is intended; check it is a choice."))
    for label, w in currency_weights.items():
        if w > limits.max_currency_weight:
            out.append(Finding("review", f"{label} exposure is {w:.0%} (limit {limits.max_currency_weight:.0%})."))
    return out


# --- 5. Does the profile agree with itself? ------------------------------------------------------------

def profile_consistency(profile: InvestorProfile, rf: float) -> list[Finding]:
    """Check target, drawdown tolerance and horizon against each other, with the numbers shown."""
    lo, hi = profile.objectives.target_range
    lim = profile.limits
    dd = profile.risk.max_drawdown
    h_lo, _ = profile.objectives.horizon_range
    out: list[Finding] = []
    vol_lo = required_vol(lo, rf, lim.assumed_sharpe)
    implied_dd = vol_lo * lim.bear_drawdown_per_vol
    if implied_dd > dd:
        vol_cap = dd / lim.bear_drawdown_per_vol
        sustainable = rf + lim.assumed_sharpe * vol_cap
        out.append(Finding(
            "warning",
            f"The {lo:.0%} low end of your target needs about {vol_lo:.0%} volatility (assumed Sharpe "
            f"{lim.assumed_sharpe:g}, risk-free {rf:.0%}). A bear market at that risk level costs roughly "
            f"{implied_dd:.0%}, more than your {dd:.0%} limit. A {dd:.0%} drawdown fits about {vol_cap:.0%} "
            f"volatility, which points to roughly {sustainable:.0%} a year. Options: accept a lower target "
            f"(about {sustainable:.0%}), accept a bigger possible drawdown (about {implied_dd:.0%}), or keep both "
            "and treat the target purely as an aspiration, which is how it is set up now."))
    if h_lo < 2 and dd <= 0.30:
        out.append(Finding(
            "info",
            f"With a {h_lo:g}-year low end, a {dd:.0%} fall may not recover inside your window, so it is worth "
            "deciding whether that limit is a pain threshold or the point where you would actually sell."))
    return out


def structure_flags(values_base: Mapping[str, float], is_etf: Mapping[str, bool], profile: InvestorProfile) -> list[Finding]:
    """Capital still to deploy and the number of single stocks against the structure in the profile."""
    out: list[Finding] = []
    invested = sum(values_base.values())
    capital = profile.investor.capital_eur
    if invested < capital * 0.98:
        out.append(Finding("info", f"Invested {invested:,.0f} of {capital:,.0f} {profile.investor.base_currency} "
                                   f"planned: {capital - invested:,.0f} still to add. New money is a chance to "
                                   "build up the positions you believe in rather than add new small ones."))
    rng = profile.portfolio_structure.stock_count_range
    n = sum(1 for t in values_base if not is_etf.get(t))
    if rng and n > rng[1]:
        out.append(Finding("review", f"{n} single stocks against a structure of {rng[0]}-{rng[1]}: a long tail "
                                     "of small stocks dilutes both research attention and results."))
    elif rng and n < rng[0]:
        out.append(Finding("info", f"{n} single stocks, fewer than the {rng[0]}-{rng[1]} in your structure."))
    return out
