"""Polite HTTP access: per-source rate limits, SQLite response cache, declared User-Agent, stale fallback.

Every collector goes through here, so rate limits and caching are enforced in one place. Responses that never
change (filed documents) can be cached permanently with `ttl_hours=None`.
"""

from __future__ import annotations

import gzip
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from portfolio_agent.cache import Store
from portfolio_agent.research.registry import Registry

_SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    url TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    body BLOB NOT NULL
);
"""
DEFAULT_AGENT = "portfolio-agent (personal research tool)"


class SourceUnavailable(Exception):
    pass


@dataclass
class Response:
    url: str
    body: bytes
    fetched_at: datetime
    from_cache: bool
    stale: bool = False

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class PoliteHttp:
    def __init__(self, store: Store, registry: Registry, opener=urllib.request.urlopen, sleep=time.sleep,
                 clock=time.monotonic):
        self.store, self.registry = store, registry
        self._open, self._sleep, self._clock = opener, sleep, clock
        self._last: dict[str, float] = {}
        store.conn.executescript(_SCHEMA)

    def _wait(self, source_id: str) -> None:
        rate = self.registry.get(source_id).rate_limit_per_sec or 1.0
        gap = 1.0 / rate
        last = self._last.get(source_id)
        if last is not None:
            delta = self._clock() - last
            if delta < gap:
                self._sleep(gap - delta)
        self._last[source_id] = self._clock()

    def get(self, source_id: str, url: str, headers: dict[str, str] | None = None,
            ttl_hours: float | None | str = "default") -> Response:
        """GET with caching. ttl_hours: "default" = the source's TTL, None = cache forever."""
        src = self.registry.get(source_id)
        ttl = src.cache_ttl_hours if ttl_hours == "default" else ttl_hours
        row = self.store.conn.execute("SELECT fetched_at, body FROM http_cache WHERE url = ?", (url,)).fetchone()
        now = datetime.now(UTC)
        if row:
            fetched = datetime.fromisoformat(row[0])
            if ttl is None or now - fetched < timedelta(hours=float(ttl)):
                return Response(url, row[1], fetched, from_cache=True)
        self._wait(source_id)
        req = urllib.request.Request(url, headers={"User-Agent": DEFAULT_AGENT, "Accept-Encoding": "gzip",
                                                   **(headers or {})})
        try:
            with self._open(req, timeout=30) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
        except urllib.error.HTTPError as exc:
            err = f"{source_id}: HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            err = f"{source_id}: {type(exc).__name__}"
        else:
            self.store.conn.execute("INSERT OR REPLACE INTO http_cache VALUES (?,?,?,?)",
                                    (url, source_id, now.isoformat(), body))
            self.store.conn.commit()
            return Response(url, body, now, from_cache=False)
        if row:  # last known copy, clearly marked
            return Response(url, row[1], datetime.fromisoformat(row[0]), from_cache=True, stale=True)
        raise SourceUnavailable(err)
