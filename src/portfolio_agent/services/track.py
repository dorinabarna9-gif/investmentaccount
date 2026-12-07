"""Track record: the latest recommendation per holding, how past calls did, and the saved full reports.

Read-only over the local database and `alerts.report_dir`. It never fetches data or calls a model. This
replaces the old standalone `agent dashboard`.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from portfolio_agent.cache import Store
from portfolio_agent.config import AppConfig
from portfolio_agent.reco.backtest import backtest
from portfolio_agent.reco.log import recent


class RecoRow(BaseModel):
    generated_at: str
    ticker: str
    action: str
    confidence: str
    summary: str


class OutcomeRow(BaseModel):
    action: str
    horizon: int
    n: int
    avg_return: float
    avg_excess: float | None
    hit_rate: float | None


class TrackView(BaseModel):
    latest: list[RecoRow]
    history: list[RecoRow]
    outcomes: list[OutcomeRow]
    skipped: dict[str, int]
    benchmark: str
    reports: list[str]


def _row(d: dict) -> RecoRow:
    return RecoRow(generated_at=str(d["generated_at"])[:16].replace("T", " "), ticker=d["ticker"],
                   action=d["action"], confidence=d["confidence"], summary=str(d.get("summary") or ""))


def report_files(cfg: AppConfig) -> list[Path]:
    return sorted(Path(cfg.alerts.report_dir).glob("*.md"), reverse=True)


def track_view(cfg: AppConfig) -> TrackView:
    reports = [p.name for p in report_files(cfg)]
    if not Path(cfg.market_data.db_path).exists():
        return TrackView(latest=[], history=[], outcomes=[], skipped={}, benchmark=cfg.benchmark, reports=reports)
    store = Store(cfg.market_data.db_path)
    rows = [_row(d) for d in recent(store, limit=500)]
    seen: set[str] = set()
    latest = [r for r in rows if not (r.ticker in seen or seen.add(r.ticker))]
    res = backtest(store, benchmark=cfg.benchmark)
    return TrackView(latest=latest, history=rows, outcomes=[OutcomeRow(**r) for r in res.summary()],
                     skipped=res.skipped, benchmark=cfg.benchmark, reports=reports)


def read_report(cfg: AppConfig, name: str) -> str:
    """Only a file that `report_files` lists can be read (no paths from the request reach the filesystem)."""
    for p in report_files(cfg):
        if p.name == name:
            return p.read_text(encoding="utf-8")
    raise FileNotFoundError(name)
