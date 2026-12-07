"""Your decisions on alerts, kept in the agent's SQLite database. The record is yours: the app never acts on it."""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel


class Decision(BaseModel):
    id: int
    ticker: str
    decided_at: datetime
    choice: str  # hold | add | trim
    note: str
    leaning: str  # what the alert suggested
    confidence: str
    trigger: str


def _db() -> sqlite3.Connection:
    from portfolio_agent.config import load_config

    path = Path(os.environ.get("AGENT_DB") or load_config(os.environ.get("AGENT_CONFIG", "config.yaml")).market_data.db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE IF NOT EXISTS alert_decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ticker TEXT NOT NULL, decided_at TEXT NOT NULL, choice TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '', leaning TEXT NOT NULL, confidence TEXT NOT NULL, trigger TEXT NOT NULL)""")
    return con


def _row(r) -> Decision:
    return Decision(id=r[0], ticker=r[1], decided_at=datetime.fromisoformat(r[2]), choice=r[3], note=r[4],
                    leaning=r[5], confidence=r[6], trigger=r[7])


def record(ticker: str, choice: str, note: str, leaning: str, confidence: str, trigger: str) -> Decision:
    with _db() as con:
        cur = con.execute("INSERT INTO alert_decisions (ticker, decided_at, choice, note, leaning, confidence, trigger) "
                          "VALUES (?,?,?,?,?,?,?)",
                          (ticker, datetime.now(UTC).isoformat(), choice, note, leaning, confidence, trigger))
        r = con.execute("SELECT * FROM alert_decisions WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _row(r)


def history(limit: int = 100) -> list[Decision]:
    with _db() as con:
        return [_row(r) for r in con.execute("SELECT * FROM alert_decisions ORDER BY id DESC LIMIT ?", (limit,))]


def latest(ticker: str) -> Decision | None:
    with _db() as con:
        r = con.execute("SELECT * FROM alert_decisions WHERE ticker = ? ORDER BY id DESC LIMIT 1", (ticker,)).fetchone()
    return _row(r) if r else None
