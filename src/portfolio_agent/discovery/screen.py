"""Stages 2 and 3: profile filters and a transparent score. No model calls, no price or momentum inputs.

Every name that is cut gets a one-line reason, so the "considered and rejected" list explains the screen.
Fundamentals come from the provider profile (fractions: 0.25 = 25%). Market caps are compared in EUR.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from portfolio_agent.discovery.universe import COUNTRIES, theme_of
from portfolio_agent.profile import InvestorProfile
from portfolio_agent.providers.base import DataUnavailable, Profile

Lane = Literal["Core", "Speculative"]

# Inputs the score may use. Anything price-based (returns, RSI, distance from highs, momentum) is deliberately
# absent: the profile says decisions are driven by thesis, valuation and news. A test pins this list.
SCORE_INPUTS = ("operating_margin", "roe", "free_cash_flow", "ps_ttm", "market_cap", "debt_to_equity_pct",
                "revenue_growth_yoy", "earnings_growth_yoy", "peg", "pe_forward", "ev_ebitda")


@dataclass
class Candidate:
    symbol: str
    name: str | None = None
    sector: str | None = None
    industry: str | None = None
    country: str | None = None
    currency: str | None = None
    market_cap_eur: float | None = None
    lane: Lane | None = None
    theme: str | None = None
    factors: dict[str, float] = field(default_factory=dict)   # 0-1 each
    score: float = 0.0
    coverage: float = 0.0                                     # share of score weight with data
    notes: list[str] = field(default_factory=list)
    profile: Profile | None = None

    @property
    def sec_filer(self) -> bool:
        return self.country == "United States" and "." not in self.symbol


@dataclass
class Rejection:
    symbol: str
    name: str | None
    stage: str          # filter | score | financials | memory | panel (a real reject) | checks | rank
    reason: str


def _ramp(x: float | None, lo: float, hi: float) -> float | None:
    """0 at `lo`, 1 at `hi`, linear between (works for falling ramps when lo > hi)."""
    if x is None:
        return None
    if lo == hi:
        return 1.0 if x >= hi else 0.0
    t = (x - lo) / (hi - lo)
    return max(0.0, min(1.0, t))


def _num(d: dict, k: str) -> float | None:
    v = d.get(k)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def market_cap_eur(p: Profile, eur_per: Callable[[str], float | None]) -> float | None:
    """Market cap in EUR. `eur_per(ccy)` returns units of `ccy` per 1 EUR (e.g. 1.08 for USD)."""
    mc = _num(p.fundamentals, "market_cap")
    if mc is None:
        return None
    ccy = p.currency or "EUR"
    if ccy in ("GBp", "GBX"):
        ccy = "GBP"  # Yahoo quotes LSE prices in pence but market cap in pounds
    if ccy == "EUR":
        out = mc
    else:
        rate = eur_per(ccy)
        if not rate:
            return None
        out = mc / rate
    if out > 5e12:  # a pence-denominated market cap slipped through: no listed company is this large in EUR
        out /= 100
    return out


def classify(p: Profile, prof: InvestorProfile, mcap_eur: float | None, markets: list[str]) -> tuple[Lane | None, str | None, str]:
    """(lane, theme, reason). lane None = filtered out, with the reason."""
    d = prof.discovery
    countries = set().union(*(COUNTRIES.get(m, set()) for m in markets)) if markets else set()
    if (p.quote_type or "EQUITY") == "ETF":
        if not d.include_etfs or "ETFs" not in prof.portfolio_structure.instruments:
            return None, None, "ETF (discovery is stocks only)"
    elif (p.quote_type or "EQUITY") != "EQUITY":
        return None, None, f"not a stock ({p.quote_type})"
    elif "stocks" not in prof.portfolio_structure.instruments:
        return None, None, "stocks are not in the profile's instruments"
    if countries and p.country not in countries:
        return None, None, f"listed outside your markets ({p.country or 'country unknown'})"
    if prof.excludes(p.symbol.split(".")[0], p.sector) or (p.industry and prof.excludes(p.industry)):
        return None, None, "excluded in your profile"
    if mcap_eur is None:
        return None, None, "no market cap"
    if mcap_eur < d.speculative_min_market_cap_eur:
        return None, None, f"too small (market cap {mcap_eur / 1e9:.1f}bn EUR)"
    fu = p.fundamentals
    theme = theme_of(p.sector, p.industry, prof.style.preferred_themes)
    om, fcf = _num(fu, "operating_margin"), _num(fu, "free_cash_flow")
    profitable = om is not None and om > 0 and fcf is not None and fcf > 0
    if mcap_eur >= d.core_min_market_cap_eur and profitable:
        return "Core", theme, ""
    # Higher-risk names only enter the speculative sleeve, and only within a preferred theme.
    why = "unprofitable" if not profitable else f"below the core size floor ({mcap_eur / 1e9:.1f}bn EUR)"
    if theme is None:
        return None, None, f"{why} and outside your preferred themes"
    return "Speculative", theme, ""


def weights_for(prof: InvestorProfile) -> dict[str, float]:
    primary = set(prof.style.primary)
    qc, gt = "quality_compounders" in primary, "growth_thematic" in primary
    w = {"quality": 0.20 + 0.10 * qc, "growth": 0.15 + 0.10 * gt, "valuation": 0.20,
         "theme": 0.10 + 0.05 * gt, "fit": 0.10}
    total = sum(w.values())
    return {k: v / total for k, v in w.items()}


def factor_scores(p: Profile, theme: str | None, sector_weights: dict[str, float], max_sector_weight: float) -> dict[str, float]:
    """Each factor 0-1 from provider fundamentals. A factor with no data is left out (not scored as zero)."""
    fu = p.fundamentals
    out: dict[str, float] = {}

    rev = None
    mc, ps = _num(fu, "market_cap"), _num(fu, "ps_ttm")
    if mc and ps:
        rev = mc / ps
    fcf = _num(fu, "free_cash_flow")
    de = _num(fu, "debt_to_equity_pct")
    quality = [x for x in (
        _ramp(_num(fu, "operating_margin"), 0.0, 0.35),
        _ramp(_num(fu, "roe"), 0.0, 0.30),
        _ramp(fcf / rev if fcf is not None and rev else None, 0.0, 0.25),
        _ramp(de, 200.0, 50.0) if de is not None else None,
    ) if x is not None]
    if quality:
        out["quality"] = sum(quality) / len(quality)

    growth = [x for x in (_ramp(_num(fu, "revenue_growth_yoy"), 0.0, 0.25),
                          _ramp(_num(fu, "earnings_growth_yoy"), 0.0, 0.30)) if x is not None]
    if growth:
        out["growth"] = sum(growth) / len(growth)

    peg, pe, eve = _num(fu, "peg"), _num(fu, "pe_forward"), _num(fu, "ev_ebitda")
    val = [x for x in (_ramp(peg, 3.0, 1.0) if peg is not None and peg > 0 else None,
                       _ramp(pe, 45.0, 15.0) if pe is not None and pe > 0 else None,
                       _ramp(eve, 35.0, 10.0) if eve is not None and eve > 0 else None) if x is not None]
    if val:
        out["valuation"] = sum(val) / len(val)

    out["theme"] = 1.0 if theme else 0.0
    sw = sector_weights.get(p.sector or "", 0.0)
    out["fit"] = 0.0 if sw >= max_sector_weight else (1.0 if sw == 0 else 1.0 - sw / max_sector_weight)
    return out


def score(factors: dict[str, float], weights: dict[str, float]) -> tuple[float, float]:
    """(score 0-1, coverage). Missing factors drop out and the rest are re-weighted; thin data is penalised by
    coverage so a name with one good number can't top the list."""
    have = {k: w for k, w in weights.items() if k in factors}
    cov = sum(have.values())
    if not cov:
        return 0.0, 0.0
    raw = sum(factors[k] * w for k, w in have.items()) / cov
    return raw * (0.5 + 0.5 * cov), cov


def screen_names(symbols: list[str], provider, prof: InvestorProfile, markets: list[str],
                 eur_per: Callable[[str], float | None], sector_weights: dict[str, float],
                 held_names: set[str] = frozenset(),
                 on_progress: Callable[[int, int], None] | None = None) -> tuple[list[Candidate], list[Rejection]]:
    """Fetch each profile, apply the hard filters, score the survivors. Returns (scored candidates, rejections)."""
    weights = weights_for(prof)
    max_sw = prof.limits.max_sector_weight
    held = {n.casefold() for n in held_names if n}
    kept: list[Candidate] = []
    rejected: list[Rejection] = []
    for i, sym in enumerate(symbols):
        if on_progress:
            on_progress(i, len(symbols))
        try:
            p = provider.profile(sym)
        except DataUnavailable as exc:
            rejected.append(Rejection(sym, None, "filter", f"no profile data ({str(exc)[:60]})"))
            continue
        if p.name and p.name.casefold() in held:
            rejected.append(Rejection(sym, p.name, "filter", "you already own this company (another listing)"))
            continue
        mcap = market_cap_eur(p, eur_per)
        lane, theme, why = classify(p, prof, mcap, markets)
        if lane is None:
            rejected.append(Rejection(sym, p.name, "filter", why))
            continue
        f = factor_scores(p, theme, sector_weights, max_sw)
        s, cov = score(f, weights)
        kept.append(Candidate(sym, p.name, p.sector, p.industry, p.country, p.currency, mcap, lane, theme, f, s,
                              cov, profile=p))
    kept.sort(key=lambda c: c.score, reverse=True)
    return kept, rejected


def shortlist(cands: list[Candidate], prof: InvestorProfile) -> tuple[list[Candidate], list[Rejection]]:
    """Top names by score: core first, plus at most `max_speculative_ideas` speculative ones."""
    d = prof.discovery
    spec_slots = d.max_speculative_ideas
    core = [c for c in cands if c.lane == "Core"]
    spec = [c for c in cands if c.lane == "Speculative"][:spec_slots]
    picked = core[: max(0, d.shortlist - len(spec))] + spec
    ids = {id(c) for c in picked}
    cut = [Rejection(c.symbol, c.name, "score", f"score {c.score:.2f} below the shortlist cut"
                     + (" (speculative slots full)" if c.lane == "Speculative" else ""))
           for c in cands if id(c) not in ids]
    picked.sort(key=lambda c: c.score, reverse=True)
    return picked, cut
