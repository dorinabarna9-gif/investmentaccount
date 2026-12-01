"""recommendations_log: every recommendation is stored with the facts behind it, for review and later backtests."""

from __future__ import annotations

import json
import sqlite3

from portfolio_agent.cache import Store
from portfolio_agent.reco.engine import Recommendation

_SCHEMA = """
CREATE TABLE IF NOT EXISTS recommendations_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generated_at TEXT NOT NULL,
    ticker TEXT NOT NULL,
    action TEXT NOT NULL,
    confidence TEXT NOT NULL,
    price REAL,
    price_as_of TEXT,
    score REAL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reco_ticker ON recommendations_log (ticker, generated_at);
"""


def _conn(store: Store) -> sqlite3.Connection:
    store.conn.executescript(_SCHEMA)
    return store.conn


def log_recommendations(store: Store, recs: list[Recommendation]) -> None:
    c = _conn(store)
    c.executemany(
        "INSERT INTO recommendations_log (generated_at, ticker, action, confidence, price, price_as_of, score, payload)"
        " VALUES (?,?,?,?,?,?,?,?)",
        [(r.generated_at.isoformat(), r.ticker, r.action or "(not reviewed)", r.confidence or "-", r.facts.price,
          str(r.facts.price_as_of) if r.facts.price_as_of else None, None, json.dumps(r.to_dict(), default=str))
         for r in recs])
    c.commit()


def recent(store: Store, ticker: str | None = None, limit: int = 20) -> list[dict]:
    c = _conn(store)
    q = "SELECT generated_at, ticker, action, confidence, price, price_as_of, payload FROM recommendations_log"
    args: tuple = ()
    if ticker:
        q += " WHERE ticker = ?"
        args = (ticker.upper(),)
    rows = c.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
    return [json.loads(r[6]) | {"generated_at": r[0], "ticker": r[1], "action": r[2], "confidence": r[3],
                                "price": r[4], "price_as_of": r[5]} for r in rows]
