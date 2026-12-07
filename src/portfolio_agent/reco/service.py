"""Run a thesis review for one holding: gather evidence, call the reviewer, store thesis versions."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime

from portfolio_agent.assessment import Assessment, fresh_history
from portfolio_agent.cache import Store
from portfolio_agent.config import AppConfig
from portfolio_agent.llm.client import LLM
from portfolio_agent.news.models import NewsBundle
from portfolio_agent.providers.base import DataUnavailable, MarketDataProvider
from portfolio_agent.reco import thesis as thesis_store
from portfolio_agent.reco.engine import Recommendation
from portfolio_agent.reco.evidence import build_evidence, market_context
from portfolio_agent.reco.panel import run_panel
from portfolio_agent.reco.review import ReviewResult, build_prompt, run_review


def previous_call(store: Store, ticker: str) -> dict | None:
    try:
        rows = store.conn.execute("SELECT generated_at, payload FROM recommendations_log WHERE ticker = ? "
                                  "ORDER BY id DESC LIMIT 50", (ticker.upper(),)).fetchall()
    except Exception:
        return None
    for ts, payload in rows:
        d = json.loads(payload)
        rv = d.get("review")
        if d.get("action") and rv:
            return {"date": ts[:10], "action": d["action"], "confidence": d.get("confidence"),
                    "rationale": (rv.get("action_rationale") or {}).get("text", "")}
    return None


def is_sec_filer(symbol: str | None, is_etf: bool) -> bool:
    """US listings (no exchange suffix like .DE) of operating companies file with the SEC; ETFs don't."""
    return bool(symbol) and not is_etf and "." not in symbol


def review_holding(rec: Recommendation, a: Assessment, cfg: AppConfig, provider: MarketDataProvider, store: Store,
                   llm: LLM, news: NewsBundle | None, now: datetime | None = None, edgar=None,
                   registry=None, panel_llm: LLM | None = None) -> tuple[Recommendation, ReviewResult]:
    """Gather evidence, let the analyst panel brief and debate (when `panel_llm` is given), then run the
    thesis review that makes the call. The result's token counts include the panel."""
    now = now or datetime.now(UTC)
    f = rec.facts
    prof = a.profiles.get(f.ticker)
    hist = a.histories.get(f.ticker)
    long_hist = fin = None
    gaps = list(rec.data_gaps)
    if f.symbol:
        try:
            long_hist = fresh_history(provider, f.symbol, 5 * 365 + 40)
        except DataUnavailable as exc:
            gaps.append(f"no 5-year price history: {exc}")
        get_fin = getattr(provider, "financials", None)
        if get_fin and not f.is_etf:
            try:
                fin = get_fin(f.symbol)
            except DataUnavailable as exc:
                gaps.append(f"financial statements unavailable: {exc}")
    evidence, ev_gaps = build_evidence(f, rec.flags, hist, long_hist, prof, fin, news,
                                       share_weight=cfg.llm.share_position_sizes,
                                       publisher_tier=registry.publisher_tier if registry else None,
                                       mandate=cfg.profile.mandate_lines())
    gaps += ev_gaps
    if edgar is not None and is_sec_filer(f.symbol, f.is_etf):
        from portfolio_agent.research.edgar_evidence import edgar_evidence

        f_items, f_gaps = edgar_evidence(edgar, f.symbol, now.date())
        evidence = f_items + evidence
        gaps += f_gaps
    elif not f.is_etf:
        gaps.append("no primary filings collected (not an SEC filer, or EDGAR not configured)")
    if f.is_etf:
        gaps.append("ETF: no look-through to its holdings; judge the fund's theme, cost and role in the portfolio")
    panel = None
    if panel_llm is not None:
        bench = None
        try:
            bench = fresh_history(provider, cfg.benchmark, 400)
        except DataUnavailable as exc:
            gaps.append(f"no benchmark history for market context: {exc}")
        evidence += market_context(f, hist, bench, a.macro)
        header = (f"Holding: {f.name or f.ticker} (ticker {f.ticker}{', ETF' if f.is_etf else ''}"
                  f"{', sector ' + f.sector if f.sector else ''}). Today (UTC): {now:%Y-%m-%d}. "
                  "Why it is being reviewed: " + ("; ".join(x.detail for x in rec.flags if x.kind == "review")
                                                  or "scheduled review"))
        panel = run_panel(panel_llm, header, evidence)
    current = thesis_store.current(store, f.ticker)
    prompt = build_prompt(f, evidence, rec.flags, current, previous_call(store, f.ticker), [], gaps, now,
                          (prof.fundamentals.get("business_summary") if prof else None),
                          panel.transcript() if panel else None)
    result = run_review(llm, prompt, evidence, rec.flags)
    if panel is not None:
        result = replace(result, input_tokens=result.input_tokens + panel.input_tokens,
                         output_tokens=result.output_tokens + panel.output_tokens)
    r = result.review
    if r is not None and not result.fell_back_to_hold:
        if current is None:
            thesis_store.save(store, f.ticker, r.thesis, "drafted by the agent from the evidence; please check", now=now)
        elif r.thesis_revised and r.thesis != current.thesis:
            thesis_store.save(store, f.ticker, r.thesis, r.revision_reason or "revised by the agent", now=now)
    payload = r.model_dump() if r else None
    if payload is not None:
        payload["evidence"] = [e.__dict__ for e in evidence]
        payload["violations"] = result.violations
        payload["model"] = result.model
        payload["fell_back_to_hold"] = result.fell_back_to_hold
        if panel is not None:
            payload["panel"] = panel.to_dict() | {"dissent": panel.dissent(result.action)}
    if result.fell_back_to_hold:
        summary = "Hold by default: the review failed its checks (" + "; ".join(result.violations[:3]) + ")"
    else:
        summary = r.action_rationale.text
    return replace(rec, action=result.action, confidence=result.confidence, summary=summary, review=payload,
                   data_gaps=gaps, generated_at=now), result
