"""Investment theses with full version history.

A thesis says why we own a holding, what has to remain true, and what would prove it wrong. The agent
drafts version 1 (status `draft_unconfirmed`); you confirm or edit it. Every later version records why.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from portfolio_agent.cache import Store

_SCHEMA = """
CREATE TABLE IF NOT EXISTS theses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,          -- draft_unconfirmed | confirmed
    author TEXT NOT NULL,          -- agent | you
    reason TEXT NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE (ticker, version)
);
"""


class Thesis(BaseModel):
    why_own: str = Field(description="Why we own it, in two to four sentences")
    must_remain_true: list[str] = Field(description="Three to five checkable conditions the investment depends on")
    would_prove_wrong: list[str] = Field(description="Specific developments that would break the thesis")
    horizon: str = Field(description="Investment horizon, e.g. '3-5 years'")


@dataclass
class ThesisVersion:
    ticker: str
    version: int
    created_at: datetime
    status: str
    author: str
    reason: str
    thesis: Thesis


def _conn(store: Store):
    store.conn.executescript(_SCHEMA)
    return store.conn


def _row(r) -> ThesisVersion:
    return ThesisVersion(r[0], r[1], datetime.fromisoformat(r[2]), r[3], r[4], r[5], Thesis.model_validate_json(r[6]))


def current(store: Store, ticker: str) -> ThesisVersion | None:
    r = _conn(store).execute("SELECT ticker, version, created_at, status, author, reason, payload FROM theses "
                             "WHERE ticker = ? ORDER BY version DESC LIMIT 1", (ticker.upper(),)).fetchone()
    return _row(r) if r else None


def history(store: Store, ticker: str) -> list[ThesisVersion]:
    rows = _conn(store).execute("SELECT ticker, version, created_at, status, author, reason, payload FROM theses "
                                "WHERE ticker = ? ORDER BY version", (ticker.upper(),)).fetchall()
    return [_row(r) for r in rows]


def save(store: Store, ticker: str, thesis: Thesis, reason: str, author: str = "agent",
         status: str = "draft_unconfirmed", now: datetime | None = None) -> ThesisVersion:
    c = _conn(store)
    prev = current(store, ticker)
    version = (prev.version + 1) if prev else 1
    now = now or datetime.now(UTC)
    c.execute("INSERT INTO theses (ticker, version, created_at, status, author, reason, payload) VALUES (?,?,?,?,?,?,?)",
              (ticker.upper(), version, now.isoformat(), status, author, reason, thesis.model_dump_json()))
    c.commit()
    return ThesisVersion(ticker.upper(), version, now, status, author, reason, thesis)


def confirm(store: Store, ticker: str) -> ThesisVersion | None:
    cur = current(store, ticker)
    if cur is None or cur.status == "confirmed":
        return cur
    return save(store, ticker, cur.thesis, f"confirmed by you (was v{cur.version})", author="you", status="confirmed")


def as_json(v: ThesisVersion) -> str:
    return json.dumps({"version": v.version, "status": v.status, "author": v.author, **v.thesis.model_dump()})
