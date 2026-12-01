"""View models: exactly what each screen shows, as JSON-friendly pydantic objects. No UI code here."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from portfolio_agent import DISCLAIMER
from portfolio_agent.alerts import DropAlert, render_alert_text
from portfolio_agent.briefing import build_briefing, day_moves, render_briefing
from portfolio_agent.portfolio.targets import Finding, target_progress
from portfolio_agent.services import decisions
from portfolio_agent.services.snapshot import Snapshot

_EUROPE = {"Germany", "France", "Netherlands", "Ireland", "United Kingdom", "Switzerland", "Italy", "Spain",
           "Sweden", "Denmark", "Finland", "Norway", "Belgium", "Austria", "Portugal", "Luxembourg"}


def region_of(country: str | None, is_etf: bool) -> str:
    if is_etf:
        return "ETF (no look-through)"
    if not country:
        return "Unknown"
    if country in ("United States", "Canada"):
        return "North America"
    if country in _EUROPE:
        return "Europe"
    return "Other"


class FindingView(BaseModel):
    level: str
    text: str

    @classmethod
    def of(cls, f: Finding) -> FindingView:
        return cls(level=f.level, text=f.text)


class MarketItem(BaseModel):
    label: str
    value: float | None
    change_1d: float | None
    as_of: datetime | None
    stale: bool


class PortfolioSummary(BaseModel):
    currency: str
    total: float | None
    invested: float | None
    cash: float | None
    day_change: float | None
    day_change_pct: float | None
    unrealised: float | None
    unrealised_pct: float | None
    realised: float | None
    dividends: float | None
    capital_planned: float
    still_to_add: float | None


class TodayView(BaseModel):
    generated_at: datetime
    market: list[MarketItem]
    portfolio: PortfolioSummary
    target_low: float
    target_high: float
    target_findings: list[FindingView]
    briefing: str
    action_needed: bool
    alert_count: int
    notes: list[str]
    disclaimer: str = DISCLAIMER


def _f(x) -> float | None:
    return None if x is None else float(x)


def portfolio_summary(s: Snapshot) -> PortfolioSummary:
    v = s.assessment.valuation
    day = day_moves(s.assessment)
    total = _f(v.total_value_base)
    day_change = sum(x for x, _ in day.values()) if day else None
    invested, unreal = _f(v.invested_value_base), _f(v.unrealised_pnl_base)
    cost = invested - unreal if invested is not None and unreal is not None else None
    capital = s.cfg.profile.investor.capital_eur
    return PortfolioSummary(
        currency=v.base_currency, total=total, invested=invested, cash=_f(v.cash_base), day_change=day_change,
        day_change_pct=(day_change / (total - day_change)) if day_change is not None and total else None,
        unrealised=unreal, unrealised_pct=(unreal / cost) if cost else None, realised=_f(v.realised_pnl_base),
        dividends=_f(v.dividends_base), capital_planned=capital,
        still_to_add=max(capital - total, 0.0) if total is not None else None,
    )


def today_view(s: Snapshot) -> TodayView:
    a = s.assessment
    lo, hi = s.cfg.profile.objectives.target_range
    b = build_briefing(a, s.news, s.alerts, s.built_at)
    return TodayView(
        generated_at=s.built_at,
        market=[MarketItem(label=m.label, value=m.value, change_1d=m.change_1d, as_of=m.as_of, stale=m.stale)
                for m in a.macro],
        portfolio=portfolio_summary(s), target_low=lo, target_high=hi,
        target_findings=[FindingView.of(f) for f in target_progress(a.risk, (lo, hi))],
        briefing=render_briefing(b), action_needed=b.action_needed, alert_count=len(s.alerts),
        notes=s.notes + b.notes,
    )


# --- Portfolio ---------------------------------------------------------------------------------------

class HoldingRow(BaseModel):
    ticker: str
    name: str | None
    kind: str  # Stock / ETF
    sector: str
    region: str
    currency: str
    quantity: float
    weight: float | None
    cost_eur: float | None
    value_eur: float | None
    pnl_eur: float | None
    pnl_pct: float | None
    fx_effect_eur: float | None
    price: float | None
    price_as_of: datetime | None
    thesis_status: str


class Slice(BaseModel):
    label: str
    weight: float


class ScenarioView(BaseModel):
    name: str
    portfolio_return: float | None
    covered_weight: float
    proxied: list[str]
    missing: list[str]


class RiskPanel(BaseModel):
    limit: float
    worst_loss: float | None
    worst_label: str | None
    volatility: float | None
    max_drawdown_1y: float | None
    beta: float | None
    sharpe: float | None
    observations: int | None
    scenarios: list[ScenarioView]
    downside: list[FindingView]
    fit: list[FindingView]
    flags: list[FindingView]
    consistency: list[FindingView]
    issues: list[str]


class PortfolioView(BaseModel):
    generated_at: datetime
    summary: PortfolioSummary
    holdings: list[HoldingRow]
    allocation: dict[str, list[Slice]]  # position / sector / region / currency
    concentration: dict[str, float]
    risk: RiskPanel | None
    issues: list[str]
    disclaimer: str = DISCLAIMER


def holdings_rows(s: Snapshot) -> list[HoldingRow]:
    a = s.assessment
    rows = []
    for p in sorted(a.valuation.positions, key=lambda p: -(p.market_value_base or 0)):
        prof = a.profiles.get(p.ticker)
        etf = bool(prof and prof.quote_type == "ETF")
        cost = _f(p.cost_basis_base)
        pnl = _f(p.unrealised_pnl_base)
        rows.append(HoldingRow(
            ticker=p.ticker, name=prof.name if prof else None, kind="ETF" if etf else "Stock",
            sector=("ETF" if etf else (prof.sector if prof and prof.sector else "Unknown")),
            region=region_of(prof.country if prof else None, etf), currency=p.currency,
            quantity=float(p.quantity), weight=_f(p.weight), cost_eur=cost, value_eur=_f(p.market_value_base),
            pnl_eur=pnl, pnl_pct=(pnl / cost) if pnl is not None and cost else None,
            fx_effect_eur=_f(p.split.fx_effect_base) if p.split else None, price=_f(p.price_local),
            price_as_of=p.price_as_of, thesis_status="No thesis yet",
        ))
    return rows


def _slices(d: dict[str, float]) -> list[Slice]:
    return [Slice(label=k, weight=v) for k, v in sorted(d.items(), key=lambda kv: -kv[1])]


def risk_panel(s: Snapshot) -> RiskPanel:
    rr = s.risk_review
    r = s.assessment.risk
    limit = s.cfg.profile.risk.max_drawdown
    losses = []
    if rr:
        losses = [(sc.scenario.name, -sc.portfolio_return) for sc in rr.scenarios if sc.portfolio_return is not None]
    if r:
        losses.append(("Worst fall in the last year (simulated)", -r.max_drawdown))
    worst = max(losses, key=lambda x: x[1]) if losses else None
    return RiskPanel(
        limit=limit, worst_loss=worst[1] if worst else None, worst_label=worst[0] if worst else None,
        volatility=r.volatility_ann if r else None, max_drawdown_1y=r.max_drawdown if r else None,
        beta=r.beta if r else None, sharpe=r.sharpe if r else None, observations=r.observations if r else None,
        scenarios=[ScenarioView(name=sc.scenario.name, portfolio_return=sc.portfolio_return,
                                covered_weight=sc.covered_weight, proxied=sc.proxied, missing=sc.missing)
                   for sc in (rr.scenarios if rr else [])],
        downside=[FindingView.of(f) for f in (rr.downside if rr else [])],
        fit=[FindingView.of(f) for f in (rr.fit if rr else [])],
        flags=[FindingView.of(f) for f in (rr.flags if rr else [])],
        consistency=[FindingView.of(f) for f in (rr.consistency if rr else [])],
        issues=rr.issues if rr else [],
    )


def portfolio_view(s: Snapshot) -> PortfolioView:
    rows = holdings_rows(s)
    weights = {r.ticker: r.weight for r in rows if r.weight is not None}

    def group(key) -> dict[str, float]:
        out: dict[str, float] = {}
        for r in rows:
            if r.weight is not None:
                out[key(r)] = out.get(key(r), 0.0) + r.weight
        return out

    return PortfolioView(
        generated_at=s.built_at, summary=portfolio_summary(s), holdings=rows,
        allocation={"Position": _slices(weights), "Sector": _slices(group(lambda r: r.sector)),
                    "Region": _slices(group(lambda r: r.region)), "Currency": _slices(group(lambda r: r.currency))},
        concentration=s.assessment.concentration, risk=risk_panel(s), issues=s.assessment.issues,
    )


# --- Alerts ------------------------------------------------------------------------------------------

class Evidence(BaseModel):
    text: str
    cites: list[str]
    sources: list[str]  # "Source, YYYY-MM-DD, url"


class AlertView(BaseModel):
    ticker: str
    company: str | None
    triggers: list[str]
    move_1d: float | None
    move_5d: float | None
    from_20d_high: float | None
    from_52w_high: float | None
    valuation: list[str]
    cause: str | None
    cause_reasoning: str | None
    what_happened: list[Evidence]
    leaning: str
    confidence: str
    reasoning: str | None
    notes: list[str]
    model: str | None
    text: str
    last_decision: decisions.Decision | None = None


class AlertsView(BaseModel):
    generated_at: datetime
    alerts: list[AlertView]
    history: list[decisions.Decision]
    model_available: bool
    disclaimer: str = DISCLAIMER


def alert_view(al: DropAlert) -> AlertView:
    a = al.assessment
    by_id = {i.id: i for i in al.items}
    ev = [Evidence(text=p.text, cites=p.cites,
                   sources=[f"{by_id[c].source}, {by_id[c].published_at:%Y-%m-%d}, {by_id[c].url}"
                            for c in p.cites if c in by_id]) for p in (a.what_happened if a else [])]
    e = al.event
    return AlertView(
        ticker=e.ticker, company=al.company, triggers=e.triggers, move_1d=e.move_1d, move_5d=e.move_5d,
        from_20d_high=e.from_20d_high, from_52w_high=e.from_52w_high, valuation=al.valuation,
        cause=a.cause if a else None, cause_reasoning=a.cause_reasoning if a else None, what_happened=ev,
        leaning=al.leaning, confidence=al.confidence, reasoning=a.reasoning if a and a.leaning == al.leaning else None,
        notes=al.notes, model=al.model, text=render_alert_text(al), last_decision=decisions.latest(e.ticker),
    )


def alerts_view(s: Snapshot) -> AlertsView:
    return AlertsView(generated_at=s.built_at, alerts=[alert_view(a) for a in s.alerts], history=decisions.history(),
                      model_available=s.model_used)


class DecisionIn(BaseModel):
    ticker: str
    choice: str = Field(pattern="^(hold|add|trim)$")
    note: str = ""
