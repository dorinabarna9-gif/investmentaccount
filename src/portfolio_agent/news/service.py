"""Collect, cache, filter and rank news for one holding.

Raw provider responses are cached in SQLite (reusing the market-data `Store`), so repeated runs
respect rate limits and old analyses can be replayed. If a fetch fails, the last cached copy is
used and the failure is reported under `issues`; it is never silently ignored.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from portfolio_agent.cache.store import Store
from portfolio_agent.news.filter import select_items
from portfolio_agent.news.models import NewsBundle, NewsItem
from portfolio_agent.news.providers import NewsProvider, NewsUnavailable


class NewsService:
    def __init__(self, providers: list[NewsProvider], store: Store, ttl: timedelta = timedelta(minutes=15),
                 refresh: bool = False):
        self.providers = providers
        self.store = store
        self.ttl = ttl
        self.refresh = refresh

    def _fetch_cached(self, p: NewsProvider, symbol: str | None, since: datetime, until: datetime,
                      issues: list[str]) -> list[NewsItem]:
        key = f"news|{p.name}|{symbol or '*'}|{since.date()}"
        hit = self.store.get(key)
        now = datetime.now(UTC)
        if hit and not self.refresh and now - hit[0] < self.ttl:
            return [NewsItem.model_validate(d) for d in json.loads(hit[1])]
        try:
            items = p.fetch(symbol, since, until)
        except NewsUnavailable as exc:
            if hit:
                issues.append(f"{p.name}: {exc}; using cached copy from {hit[0]:%Y-%m-%d %H:%M} UTC (STALE)")
                return [NewsItem.model_validate(d) for d in json.loads(hit[1])]
            issues.append(f"{p.name}: {exc}")
            return []
        self.store.put(key, p.name, "news", symbol or "*", now,
                       json.dumps([i.model_dump(mode="json") for i in items]))
        return items

    def collect(self, ticker: str, symbol: str, company: str | None, days: int = 7, max_items: int = 8,
                now: datetime | None = None) -> NewsBundle:
        now = now or datetime.now(UTC)
        since = now - timedelta(days=days)
        issues: list[str] = []
        raw: list[NewsItem] = []
        used: list[str] = []
        for p in self.providers:
            got = self._fetch_cached(p, symbol if p.per_ticker else None, since, now, issues)
            if got or not any(p.name in i for i in issues):
                used.append(p.name)
            raw += [i.model_copy(update={"ticker": ticker if p.per_ticker else None}) for i in got]
        items, irrelevant, dups = select_items(raw, ticker, company, now, max_items=max_items)
        if not items:
            issues.append(f"No relevant news for {ticker} in the last {days} days"
                          + ("" if raw else " (no provider returned any items)"))
        return NewsBundle(ticker=ticker, company=company, items=items, fetched=len(raw),
                          dropped_irrelevant=irrelevant, dropped_duplicates=dups, issues=issues,
                          sources=used, generated_at=now)
