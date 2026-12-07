"""Run discovery end to end: universe → profile filters → score → panel buy case → rank, size, store.

Advisory only. A run never buys anything; `adopt` only copies an idea's draft thesis into the theses table so the
normal thesis review takes over once you decide to buy.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta

from portfolio_agent.cache import Store
from portfolio_agent.config import AppConfig
from portfolio_agent.discovery.review import (
    CaseResult,
    build_prompt,
    header_for,
    run_case,
)
from portfolio_agent.discovery.screen import (
    Candidate,
    Rejection,
    screen_names,
    shortlist,
)
from portfolio_agent.discovery.universe import build_universe
from portfolio_agent.providers.base import DataUnavailable, MarketDataProvider

_SCHEMA = """
CREATE TABLE IF NOT EXISTS discovery_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generated_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""

_CONVICTION = {"high": 3, "medium": 2, "low": 1}
_VERDICT = {"Buy": 2, "Watch": 1}


@dataclass
class Holdings:
    """What discovery needs to know about the current portfolio. No amounts or cost basis."""

    symbols: set[str] = field(default_factory=set)        # Revolut tickers and provider symbols
    names: set[str] = field(default_factory=set)
    sector_weights: dict[str, float] = field(default_factory=dict)
    stock_names: list[str] = field(default_factory=list)  # "Name (TICKER, sector)" for the replace question
    n_stocks: int = 0
    worst_stress_loss: float | None = None                # e.g. -0.24 = the worst historical scenario
    eur_rates: dict[str, float] = field(default_factory=dict)  # units of currency per 1 EUR


@dataclass
class Sizing:
    weight: float
    eur: float
    note: str = ""


@dataclass
class Idea:
    rank: int
    symbol: str
    name: str | None
    lane: str
    theme: str | None
    sector: str | None
    country: str | None
    score: float
    factors: dict[str, float]
    sizing: Sizing
    verdict: str | None = None          # Buy | Watch; None when the panel did not run (dry run, no key)
    conviction: str | None = None
    case: dict | None = None            # the validated BuyCase
    panel: dict | None = None
    evidence_depth: str = ""            # "SEC filings + data + news" or thinner
    data_gaps: list[str] = field(default_factory=list)


@dataclass
class DiscoveryRun:
    generated_at: datetime
    universe_source: str
    considered: int
    ideas: list[Idea]
    rejected: list[Rejection]
    notes: list[str]
    reviewed: bool
    input_tokens: int = 0
    output_tokens: int = 0
    id: int | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["generated_at"] = self.generated_at.isoformat()
        return d


# --- helpers ---------------------------------------------------------------------------------------------------

def eur_converter(provider: MarketDataProvider, known: dict[str, float]) -> Callable[[str], float | None]:
    """Units of `ccy` per 1 EUR, from the assessment's rates or the provider (EURUSD=X style), memoised."""
    rates = dict(known)

    def get(ccy: str) -> float | None:
        if ccy == "EUR":
            return 1.0
        if ccy not in rates:
            try:
                rates[ccy] = provider.history(f"EUR{ccy}=X", 10).last_close  # type: ignore[assignment]
            except DataUnavailable:
                rates[ccy] = None  # type: ignore[assignment]
        return rates[ccy]

    return get


def annual_vol(provider: MarketDataProvider, symbol: str) -> float | None:
    try:
        h = provider.history(symbol, 400)
    except DataUnavailable:
        return None
    r = h.bars["close"].pct_change().dropna()
    return float(r.std() * math.sqrt(252)) if len(r) > 60 else None


def size_idea(lane: str, cfg: AppConfig, h: Holdings, vol: float | None) -> Sizing:
    """Starter size from the profile, then shrunk if the stress estimate with the idea added nears your limit."""
    p = cfg.profile
    d, lim = p.discovery, p.limits
    capital = p.investor.capital_eur
    w = min(d.core_weight if lane == "Core" else d.speculative_weight, lim.max_position_weight)
    floor_w = lim.min_position_eur / capital if capital else 0.0
    w = max(w, floor_w)
    notes = []
    if h.worst_stress_loss is not None and vol is not None:
        cand_dd = min(0.95, vol * lim.bear_drawdown_per_vol)
        cur = abs(min(0.0, h.worst_stress_loss))
        limit = p.risk.max_drawdown * lim.stress_loss_buffer
        new = (1 - w) * cur + w * cand_dd
        if new > limit and cand_dd > cur:
            fit = (limit - cur) / (cand_dd - cur)
            if fit >= floor_w:
                notes.append(f"sized down from {w:.0%} so the estimated stress loss stays under "
                             f"{limit:.0%} of the portfolio")
                w = fit
            else:
                notes.append(f"adding it would take the estimated stress loss to about {new:.0%}, near or above "
                             f"your {p.risk.max_tolerated_drawdown_pct:g}% limit; consider funding it from a "
                             "higher-risk holding")
    elif vol is None:
        notes.append("no volatility estimate, so the stress check was skipped")
    return Sizing(round(w, 4), round(w * capital / 10) * 10, "; ".join(notes))


def financial_track(provider: MarketDataProvider, c: Candidate) -> tuple[bool | None, str]:
    """(passes, detail) for the core rule: positive operating income and FCF in each of the last 3 years."""
    get = getattr(provider, "financials", None)
    if get is None:
        return None, "no statements provider"
    try:
        fin = get(c.symbol)
    except DataUnavailable as exc:
        return None, f"statements unavailable ({str(exc)[:60]})"
    for metric in ("operating_income", "free_cash_flow"):
        vals = [v for _, v in sorted(fin.annual.get(metric, {}).items())][-3:]
        if len(vals) < 3:
            return None, f"fewer than 3 years of {metric.replace('_', ' ')}"
        if any(v <= 0 for v in vals):
            return False, f"{metric.replace('_', ' ')} was not positive in each of the last 3 years"
    return True, ""


def recent_rejections(store: Store, days: int, now: datetime) -> dict[str, str]:
    """symbol → reason, for names the panel rejected within `days`."""
    store.conn.executescript(_SCHEMA)
    since = (now - timedelta(days=days)).isoformat()
    out: dict[str, str] = {}
    for ts, payload in store.conn.execute("SELECT generated_at, payload FROM discovery_runs WHERE generated_at >= ? "
                                          "ORDER BY id", (since,)).fetchall():
        for r in json.loads(payload).get("rejected", []):
            if r.get("stage") == "panel":
                out[r["symbol"].upper()] = f"rejected by the panel on {ts[:10]}: {r['reason'][:120]}"
    return out


def save_run(store: Store, run: DiscoveryRun) -> int:
    store.conn.executescript(_SCHEMA)
    cur = store.conn.execute("INSERT INTO discovery_runs (generated_at, payload) VALUES (?, ?)",
                             (run.generated_at.isoformat(), json.dumps(run.to_dict(), default=str)))
    store.conn.commit()
    return int(cur.lastrowid)


def latest_run(store: Store) -> dict | None:
    store.conn.executescript(_SCHEMA)
    row = store.conn.execute("SELECT id, payload FROM discovery_runs ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    d = json.loads(row[1])
    d["id"] = row[0]
    return d


def find_idea(run: dict | None, symbol: str) -> dict | None:
    if not run:
        return None
    s = symbol.upper()
    return next((i for i in run.get("ideas", []) if i["symbol"].upper() == s
                 or i["symbol"].upper().split(".")[0] == s), None)


def adopt(store: Store, idea: dict, ticker: str | None = None, now: datetime | None = None):
    """Copy an idea's draft thesis into the theses table as draft_unconfirmed. Returns the ThesisVersion."""
    from portfolio_agent.reco import thesis as thesis_store
    from portfolio_agent.reco.thesis import Thesis

    case = idea.get("case")
    if not case:
        raise ValueError(f"{idea['symbol']} has no reviewed buy case to adopt (it was a dry run)")
    t = ticker or idea["symbol"].split(".")[0].replace("-", ".")
    return thesis_store.save(store, t, Thesis.model_validate(case["thesis"]),
                             f"adopted from discovery idea {idea['symbol']} ({idea.get('verdict')}, "
                             f"{idea.get('conviction')} conviction); please check", now=now)


def digest(run: dict) -> str:
    """Short bullets for Telegram, matching `reporting.detail: short_bullets`."""
    L = [f"Discovery ({run['generated_at'][:10]}): {len(run['ideas'])} ideas from {run['considered']} names"]
    if not run["ideas"]:
        L.append("- Nothing fits your profile well enough this time. Holding is fine.")
    for i in run["ideas"]:
        head = f"{i['rank']}. {i['name'] or i['symbol']} ({i['symbol']})"
        tag = f"{i['verdict']}, {i['conviction']}" if i.get("verdict") else f"score {i['score']:.2f}, not reviewed"
        L.append(f"- {head}: {tag}; {i['lane']}; about {i['sizing']['eur']:,.0f} EUR")
        if i.get("case"):
            L.append(f"  {i['case']['buy_case']['text'][:220]}")
    L.append("Advisory only. Full case: agent discover --report TICKER")
    return "\n".join(L)


# --- the run ---------------------------------------------------------------------------------------------------

def _evidence_for(c: Candidate, cfg: AppConfig, provider, h: Holdings, news, edgar, registry, now: datetime,
                  bench, macro) -> tuple[list, list[str], str]:
    from portfolio_agent.assessment import fresh_history
    from portfolio_agent.reco.engine import PositionFacts
    from portfolio_agent.reco.evidence import build_evidence, market_context

    gaps: list[str] = []
    hist = long_hist = fin = None
    try:
        hist = fresh_history(provider, c.symbol, 400)
    except DataUnavailable as exc:
        gaps.append(f"no price history: {exc}")
    try:
        long_hist = fresh_history(provider, c.symbol, 5 * 365 + 40)
    except DataUnavailable as exc:
        gaps.append(f"no 5-year price history: {exc}")
    get_fin = getattr(provider, "financials", None)
    if get_fin:
        try:
            fin = get_fin(c.symbol)
        except DataUnavailable as exc:
            gaps.append(f"financial statements unavailable: {exc}")
    f = PositionFacts(ticker=c.symbol, symbol=c.symbol, name=c.name, sector=c.sector,
                      price=hist.last_close if hist else None, currency=hist.currency if hist else c.currency,
                      price_as_of=hist.as_of.date() if hist and hist.as_of else None, price_stale=False)
    p = cfg.profile
    lo, hi = p.portfolio_structure.stock_count_range or (5, 8)
    mandate = p.mandate_lines() + [
        (f"This is a candidate for a NEW position in the {c.lane.lower()} lane. The portfolio holds {h.n_stocks} "
         f"individual stocks; the investor wants {lo}-{hi}."),
    ]
    if h.n_stocks >= hi:
        mandate.append(f"The portfolio is at its maximum of {hi} stocks: a Buy must replace a holding. Current "
                       "stocks: " + "; ".join(h.stock_names))
    elif h.stock_names:
        mandate.append("Current stocks: " + "; ".join(h.stock_names))
    sw = h.sector_weights.get(c.sector or "", 0.0)
    if sw:
        mandate.append(f"The investor already has {sw:.0%} of the portfolio in {c.sector}; the review limit is "
                       f"{p.limits.max_sector_weight:.0%}")
    evidence, ev_gaps = build_evidence(f, [], hist, long_hist, c.profile, fin, news,
                                       publisher_tier=registry.publisher_tier if registry else None, mandate=mandate)
    gaps += ev_gaps
    depth = "data + news"
    if edgar is not None and c.sec_filer:
        from portfolio_agent.research.edgar_evidence import edgar_evidence

        try:
            f_items, f_gaps = edgar_evidence(edgar, c.symbol, now.date())
            evidence = f_items + evidence
            gaps += f_gaps
            depth = "SEC filings + data + news"
        except Exception as exc:  # EDGAR is evidence, not a precondition
            gaps.append(f"SEC EDGAR unavailable: {str(exc)[:80]}")
    elif not c.sec_filer:
        gaps.append("not an SEC filer: no primary filings, so evidence is thinner than for US companies")
    else:
        gaps.append("SEC EDGAR not configured (set SEC_USER_AGENT)")
    evidence += market_context(f, hist, bench, macro)
    return evidence, gaps, depth


def run_discovery(cfg: AppConfig, provider: MarketDataProvider, store: Store, holdings: Holdings, *,
                  llm=None, panel_llm=None, news_for: Callable[[Candidate], object] | None = None,
                  edgar=None, registry=None, dry_run: bool = False, now: datetime | None = None,
                  progress: Callable[[str], None] | None = None, save: bool = True) -> DiscoveryRun:
    now = now or datetime.now(UTC)
    say = progress or (lambda _m: None)
    prof = cfg.profile
    d = prof.discovery
    notes: list[str] = []
    if not prof.behaviour.discovery_enabled:
        off = "discovery is turned off in investor_profile.yaml (behaviour.discovery_enabled)"
        return DiscoveryRun(now, "none", 0, [], [], [off], False)
    markets = prof.portfolio_structure.markets

    say("Building the universe…")
    uni = build_universe(provider, markets, d.speculative_min_market_cap_eur, d.universe_max, holdings.symbols)
    notes += uni.notes
    eur_per = eur_converter(provider, holdings.eur_rates)

    say(f"Screening {len(uni.symbols)} names against your profile…")
    scored, rejected = screen_names(uni.symbols, provider, prof, markets, eur_per, holdings.sector_weights,
                                    holdings.names)
    short, cut = shortlist(scored, prof)
    rejected += cut

    memory = recent_rejections(store, d.reject_memory_days, now)
    keep: list[Candidate] = []
    for c in short:
        if c.symbol.upper() in memory:
            rejected.append(Rejection(c.symbol, c.name, "memory", memory[c.symbol.upper()]))
        else:
            keep.append(c)

    say("Checking 3-year profitability for the shortlist…")
    deep: list[Candidate] = []
    spec_used = sum(c.lane == "Speculative" for c in keep)
    for c in keep:
        if len(deep) >= d.deep_review:
            rejected.append(Rejection(c.symbol, c.name, "score", f"score {c.score:.2f}: outside the top "
                                      f"{d.deep_review} sent to the panel"))
            continue
        if c.lane == "Core":
            ok, why = financial_track(provider, c)
            if ok is False:
                if c.theme and spec_used < d.max_speculative_ideas:
                    c.lane, spec_used = "Speculative", spec_used + 1
                    c.notes.append(f"moved to the speculative lane: {why}")
                else:
                    rejected.append(Rejection(c.symbol, c.name, "financials", why))
                    continue
            elif ok is None:
                c.notes.append(f"3-year profitability not verified: {why}")
        deep.append(c)

    bench = macro = None
    reviewed = bool(llm) and not dry_run
    if not reviewed:
        notes.append("dry run: no Claude calls; ideas are ranked by score only" if dry_run
                     else "no ANTHROPIC_API_KEY: ideas are ranked by score only, without a buy case")
    else:
        from portfolio_agent.assessment import fresh_history, market_snapshot

        try:
            bench = fresh_history(provider, cfg.benchmark, 400)
        except DataUnavailable as exc:
            notes.append(f"no benchmark history for market context: {exc}")
        try:
            macro, _ = market_snapshot(provider, cfg.market_data.max_price_age_days, now)
        except Exception:
            macro = None

    ideas: list[Idea] = []
    tin = tout = 0
    for c in deep:
        sizing = size_idea(c.lane or "Core", cfg, holdings, annual_vol(provider, c.symbol))
        idea = Idea(0, c.symbol, c.name, c.lane or "Core", c.theme, c.sector, c.country, round(c.score, 3),
                    {k: round(v, 3) for k, v in c.factors.items()}, sizing, data_gaps=list(c.notes))
        if not reviewed:
            idea.evidence_depth = "screen only"
            ideas.append(idea)
            continue
        say(f"Panel review: {c.name or c.symbol}…")
        news = None
        if news_for is not None:
            try:
                news = news_for(c)
            except Exception as exc:
                idea.data_gaps.append(f"news unavailable: {str(exc)[:80]}")
        evidence, gaps, depth = _evidence_for(c, cfg, provider, holdings, news, edgar, registry, now, bench, macro)
        idea.evidence_depth, idea.data_gaps = depth, idea.data_gaps + gaps
        header = header_for(c.symbol, c.name, c.sector, c.industry, c.lane or "Core", now)
        panel = None
        if panel_llm is not None:
            from portfolio_agent.reco.panel import run_panel

            panel = run_panel(panel_llm, header, evidence)
            tin, tout = tin + panel.input_tokens, tout + panel.output_tokens
        biz = c.profile.fundamentals.get("business_summary") if c.profile else None
        prompt = build_prompt(header, evidence, gaps, biz, panel.transcript() if panel else None)
        hi = (prof.portfolio_structure.stock_count_range or (5, 8))[1]
        try:
            res: CaseResult = run_case(llm, prompt, evidence, holdings.n_stocks >= hi)
        except Exception as exc:  # one failed call must not sink the run
            rejected.append(Rejection(c.symbol, c.name, "checks", f"review failed: {str(exc)[:100]}"))
            continue
        tin, tout = tin + res.input_tokens, tout + res.output_tokens
        if not res.ok:
            rejected.append(Rejection(c.symbol, c.name, "checks", "buy case failed the evidence checks: "
                                      + "; ".join(res.violations[:2])))
            continue
        case = res.case
        if case.verdict == "Reject":
            rejected.append(Rejection(c.symbol, c.name, "panel", case.counter_argument.text))
            continue
        idea.verdict, idea.conviction = case.verdict, case.conviction
        idea.case = case.model_dump()
        idea.case["evidence"] = [e.__dict__ for e in evidence]
        idea.case["model"] = res.model
        if panel is not None:
            idea.panel = panel.to_dict()
        ideas.append(idea)

    ideas.sort(key=lambda i: (_VERDICT.get(i.verdict or "", 0), _CONVICTION.get(i.conviction or "", 0), i.score),
               reverse=True)
    for i in ideas[d.max_ideas:]:
        rejected.append(Rejection(i.symbol, i.name, "rank", f"ranked below the top {d.max_ideas}"))
    ideas = ideas[: d.max_ideas]
    for n, i in enumerate(ideas, 1):
        i.rank = n
    run = DiscoveryRun(now, uni.source, len(uni.symbols), ideas, rejected, notes, reviewed, tin, tout)
    if save:
        run.id = save_run(store, run)
    return run


def holdings_from(a, pf, risk_review=None) -> Holdings:
    """Build the Holdings context from an Assessment (and optionally a RiskReview for the stress estimate)."""
    h = Holdings(eur_rates={k: float(v) for k, v in (a.fx_rates or {}).items() if v})
    for t, res in a.resolutions.items():
        h.symbols.add(t)
        if res.symbol:
            h.symbols.add(res.symbol)
    for t in (p.ticker for p in pf.open_positions()):
        h.symbols.add(t)
        prof = a.profiles.get(t)
        if prof is not None and prof.name:
            h.names.add(prof.name)
        if prof is None or prof.quote_type != "ETF":
            h.n_stocks += 1
            label = f"{prof.name} ({t}, {prof.sector})" if prof is not None and prof.name else t
            h.stock_names.append(label)
    h.sector_weights = dict(a.allocation.get("sector", {}))
    if risk_review is not None:
        losses = [s.portfolio_return for s in risk_review.scenarios if s.portfolio_return is not None]
        h.worst_stress_loss = min(losses) if losses else None
    return h
