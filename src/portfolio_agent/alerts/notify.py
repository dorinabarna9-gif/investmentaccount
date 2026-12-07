"""Alerts: pick what is worth interrupting for, skip repeats, deliver by Telegram or terminal.

An alert is a review flag (a holding needs a thesis review) or a validated review that suggests acting.
Price moves alone do not alert. The same alert is not re-sent within
`cooldown_hours`, tracked in the `alerts_sent` table. Telegram needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID;
the message carries only tickers and rule text (no quantities or values).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from portfolio_agent.cache import Store
from portfolio_agent.reco.engine import Recommendation

_SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts_sent (
    key TEXT PRIMARY KEY,
    sent_at TEXT NOT NULL
);
"""


@dataclass
class Alert:
    ticker: str
    rule: str
    severity: str
    text: str

    @property
    def key(self) -> str:
        return f"{self.ticker}|{self.rule}|{self.severity}"


class Notifier(Protocol):
    def send(self, text: str) -> None: ...


class NotifyError(Exception):
    pass


class TerminalNotifier:
    def __init__(self, console) -> None:  # rich Console
        self.console = console

    def send(self, text: str) -> None:
        from rich.markup import escape

        self.console.print(escape(text))


class TelegramNotifier:
    def __init__(self, token: str, chat_id: str, timeout: float = 15) -> None:
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        self.chat_id = chat_id
        self.timeout = timeout

    def send(self, text: str) -> None:
        data = urllib.parse.urlencode({"chat_id": self.chat_id, "text": text[:4000]}).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(self._url, data=data), timeout=self.timeout) as r:
                body = json.loads(r.read())
        except urllib.error.HTTPError as exc:  # never include the URL: it contains the bot token
            raise NotifyError(f"Telegram rejected the message (HTTP {exc.code}); check the token and chat id") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise NotifyError(f"Could not reach Telegram: {type(exc).__name__}") from None
        if not body.get("ok"):
            raise NotifyError("Telegram returned ok=false")


def select_alerts(recs: list[Recommendation]) -> list[Alert]:
    out = []
    for r in recs:
        for f in r.flags:
            if f.kind == "review":
                out.append(Alert(r.ticker, f.rule, "review", f"{r.ticker}: review needed: {f.detail}"))
        if r.action in ("Buy more", "Trim", "Sell") and r.review and not r.review.get("fell_back_to_hold"):
            out.append(Alert(r.ticker, f"call_{r.action}", "call", f"{r.ticker}: thesis review suggests {r.action} "
                             f"({r.confidence} confidence): {r.summary[:200]}"))
    return out


def new_alerts(store: Store, alerts: list[Alert], now: datetime, cooldown_hours: float = 24) -> list[Alert]:
    """Alerts not already sent within the cooldown. Does not record them: call `mark_sent` after delivery."""
    store.conn.executescript(_SCHEMA)
    fresh = []
    for a in alerts:
        row = store.conn.execute("SELECT sent_at FROM alerts_sent WHERE key = ?", (a.key,)).fetchone()
        if row is None or now - datetime.fromisoformat(row[0]) >= timedelta(hours=cooldown_hours):
            fresh.append(a)
    return fresh


def mark_sent(store: Store, alerts: list[Alert], now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    store.conn.executescript(_SCHEMA)
    store.conn.executemany("INSERT OR REPLACE INTO alerts_sent VALUES (?,?)", [(a.key, now.isoformat()) for a in alerts])
    store.conn.commit()


def format_alerts(alerts: list[Alert]) -> str:
    lines = ["Portfolio alerts (advisory only, not advice):"]
    lines += [f"{'🔵' if a.severity == 'call' else '🟡' if a.severity == 'review' else '•'} {a.text}" for a in alerts]
    return "\n".join(lines)
