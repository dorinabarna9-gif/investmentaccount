"""News providers. Each returns raw `NewsItem`s; filtering and dedupe happen later.

HTTP goes through an injectable `http_get` so tests run offline. The default uses urllib, which
honours the environment's proxy settings. API keys are sent in headers, never in URLs.
"""

from __future__ import annotations

import calendar
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol

import feedparser

from portfolio_agent.news.models import NewsItem

log = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; portfolio-agent personal use)"
HttpGet = Callable[[str, dict[str, str]], bytes]


class NewsUnavailable(Exception):
    """A provider could not be reached or returned something unusable."""


def default_http_get(url: str, headers: dict[str, str]) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read()
    except urllib.error.HTTPError as exc:
        raise NewsUnavailable(f"HTTP {exc.code} from {urllib.parse.urlparse(url).netloc}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise NewsUnavailable(f"{urllib.parse.urlparse(url).netloc}: {exc}") from exc


class NewsProvider(Protocol):
    name: str
    per_ticker: bool  # True: fetch(symbol) is specific to a company; False: a general market feed

    def fetch(self, symbol: str | None, since: datetime, until: datetime) -> list[NewsItem]: ...


class FinnhubNews:
    """Finnhub `company-news` (free tier: US-listed companies, ~1 year of history)."""

    name = "finnhub"
    per_ticker = True

    def __init__(self, api_key: str, http_get: HttpGet = default_http_get):
        self._key = api_key
        self._get = http_get

    def fetch(self, symbol: str | None, since: datetime, until: datetime) -> list[NewsItem]:
        assert symbol
        qs = urllib.parse.urlencode({"symbol": symbol, "from": since.date().isoformat(),
                                     "to": until.date().isoformat()})
        raw = self._get(f"https://finnhub.io/api/v1/company-news?{qs}", {"X-Finnhub-Token": self._key})
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise NewsUnavailable("finnhub: invalid JSON") from exc
        if not isinstance(data, list):
            raise NewsUnavailable(f"finnhub: {str(data)[:120]}")
        now = datetime.now(UTC)
        items = []
        for d in data:
            try:
                items.append(NewsItem(
                    ticker=symbol, headline=str(d["headline"]).strip(), summary=str(d.get("summary") or "").strip(),
                    source=str(d.get("source") or "Finnhub"), provider=self.name, url=str(d["url"]),
                    published_at=datetime.fromtimestamp(int(d["datetime"]), UTC), fetched_at=now,
                    related=[t.strip().upper() for t in str(d.get("related") or "").split(",") if t.strip()],
                ))
            except (KeyError, ValueError, TypeError):
                continue  # skip malformed rows
        return [i for i in items if i.headline and since <= i.published_at <= until + timedelta(hours=1)]


class RssNews:
    """An RSS/Atom feed. `url` may contain `{symbol}` for per-company feeds."""

    def __init__(self, name: str, url: str, http_get: HttpGet = default_http_get):
        self.name = name
        self.url = url
        self.per_ticker = "{symbol}" in url
        self._get = http_get

    def fetch(self, symbol: str | None, since: datetime, until: datetime) -> list[NewsItem]:
        url = self.url.format(symbol=urllib.parse.quote(symbol or ""))
        feed = feedparser.parse(self._get(url, {}))
        if feed.bozo and not feed.entries:
            raise NewsUnavailable(f"{self.name}: unreadable feed")
        now = datetime.now(UTC)
        items = []
        for e in feed.entries:
            ts = e.get("published_parsed") or e.get("updated_parsed")
            link, title = e.get("link"), (e.get("title") or "").strip()
            if not (ts and link and title):
                continue
            published = datetime.fromtimestamp(calendar.timegm(ts), UTC)
            if not since <= published <= until + timedelta(hours=1):
                continue
            summary = _strip_html(e.get("summary") or "")
            source = (e.get("source") or {}).get("title") if isinstance(e.get("source"), dict) else None
            items.append(NewsItem(ticker=symbol if self.per_ticker else None, headline=title, summary=summary[:600],
                                  source=source or self.name, provider=self.name, url=link,
                                  published_at=published, fetched_at=now))
        return items


def _strip_html(s: str) -> str:
    import html
    import re

    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s)).split())


DEFAULT_RSS_PER_TICKER = {
    "nasdaq": "https://www.nasdaq.com/feed/rssoutbound?symbol={symbol}",
    "seekingalpha": "https://seekingalpha.com/api/sa/combined/{symbol}.xml",
}
DEFAULT_RSS_GENERAL = {
    "investing.com": "https://www.investing.com/rss/news_25.rss",
    "bbc-business": "https://feeds.bbci.co.uk/news/business/rss.xml",
}
