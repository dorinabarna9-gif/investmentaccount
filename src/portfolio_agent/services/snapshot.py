"""One cached, shared snapshot of the portfolio for all screens.

Building it hits the network (prices, profiles, news), so it is kept in memory for a few minutes and rebuilt
on demand. The heavier risk review (long histories for the stress test) is cached separately and lazily.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from portfolio_agent.alerts import DropAlert, build_alert, detect_drops
from portfolio_agent.assessment import Assessment, assess
from portfolio_agent.config import AppConfig, load_config
from portfolio_agent.llm.summarize import TickerNewsSummary
from portfolio_agent.models import Portfolio
from portfolio_agent.news.models import NewsBundle
from portfolio_agent.risk_review import RiskReview, build_risk_review
from portfolio_agent.services.context import (
    config_path,
    llm_or_none,
    load_portfolio,
    market_provider,
    news_service,
)

MAX_AGE = timedelta(minutes=10)


@dataclass
class Snapshot:
    cfg: AppConfig
    pf: Portfolio
    assessment: Assessment
    news: dict[str, tuple[NewsBundle, TickerNewsSummary | None]]
    alerts: list[DropAlert]
    built_at: datetime
    notes: list[str] = field(default_factory=list)
    risk_review: RiskReview | None = None
    model_used: bool = False


_lock = threading.Lock()
_snap: Snapshot | None = None


def invalidate() -> None:
    global _snap
    with _lock:
        _snap = None


def _build(cfg_path: Path, refresh: bool) -> Snapshot:
    cfg = load_config(cfg_path)
    notes: list[str] = []
    pf = load_portfolio(cfg, log=notes)
    provider = market_provider(cfg, refresh)
    a = assess(pf, cfg, provider)
    llm = llm_or_none(cfg)
    if llm is None:
        notes.append("No ANTHROPIC_API_KEY: news is headline-matched and drop causes are not assessed")
    service = news_service(cfg, refresh, notes)
    news: dict[str, tuple[NewsBundle, TickerNewsSummary | None]] = {}
    for p in pf.open_positions():
        prof, res = a.profiles.get(p.ticker), a.resolutions.get(p.ticker)
        if res is None or res.symbol is None or (prof and prof.quote_type == "ETF"):
            continue
        bundle = service.collect(p.ticker, res.symbol.replace("-", "."), prof.name if prof else None,
                                 cfg.news.lookback_days, cfg.news.max_items_per_ticker)
        summary = None
        if llm and bundle.items:
            from portfolio_agent.llm import LLMError
            from portfolio_agent.llm.summarize import summarize_news

            try:
                summary = summarize_news(llm, bundle)
            except LLMError as exc:
                notes.append(f"{p.ticker}: news summary failed ({exc})")
        news[p.ticker] = (bundle, summary)
    alerts = [build_alert(llm, e, news.get(e.ticker, (None, None))[0], a.profiles.get(e.ticker), cfg.profile)
              for e in detect_drops(a.histories, cfg.risk)]
    return Snapshot(cfg, pf, a, news, alerts, datetime.now(UTC), notes, model_used=llm is not None)


def get_snapshot(refresh: bool = False, cfg_path: Path | None = None) -> Snapshot:
    global _snap
    with _lock:
        if refresh or _snap is None or datetime.now(UTC) - _snap.built_at > MAX_AGE:
            _snap = _build(cfg_path or config_path(), refresh)
        return _snap


def get_risk_review(refresh: bool = False) -> tuple[Snapshot, RiskReview]:
    snap = get_snapshot(refresh)
    with _lock:
        if snap.risk_review is None or refresh:
            snap.risk_review = build_risk_review(snap.pf, snap.cfg, market_provider(snap.cfg, refresh),
                                                 snap.assessment)
        return snap, snap.risk_review
