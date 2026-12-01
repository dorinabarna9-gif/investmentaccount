"""News fetching, relevance filtering, dedupe and caching, all offline."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from portfolio_agent.cache.store import Store
from portfolio_agent.news.filter import (
    company_aliases,
    dedupe,
    is_similar_title,
    normalize_url,
    relevance_score,
    select_items,
)
from portfolio_agent.news.models import NewsItem
from portfolio_agent.news.providers import FinnhubNews, NewsUnavailable, RssNews
from portfolio_agent.news.service import NewsService

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def item(headline: str, summary: str = "", url: str | None = None, hours_ago: float = 3, ticker: str | None = None,
         related: list[str] | None = None, source: str = "Wire") -> NewsItem:
    return NewsItem(ticker=ticker, headline=headline, summary=summary, source=source, provider="test",
                    url=url or f"https://news.example.com/{abs(hash(headline))}",
                    published_at=NOW - timedelta(hours=hours_ago), fetched_at=NOW, related=related or [])


def test_company_aliases() -> None:
    assert company_aliases("NVIDIA Corporation") == ["NVIDIA"]
    assert company_aliases("Amazon.com, Inc.") == ["Amazon.com", "Amazon"]
    assert company_aliases("Alphabet Inc.") == ["Alphabet"]
    assert company_aliases(None) == []


def test_normalize_url_strips_tracking_and_www() -> None:
    a = normalize_url("https://www.Example.com/a/b/?utm_source=x&id=7#frag")
    b = normalize_url("https://example.com/a/b?id=7")
    assert a == b


def test_similar_titles() -> None:
    assert is_similar_title("Nvidia stock jumps after earnings beat", "Nvidia stock jumps after earnings beat!")
    assert is_similar_title("Nvidia stock jumps after earnings beat", "NVIDIA stock jumps after an earnings beat")
    assert not is_similar_title("Nvidia stock jumps after earnings beat", "Apple unveils new iPhone lineup")
    assert not is_similar_title("Nvidia to buy back shares", "Nvidia faces probe over chip exports")
    # one differing key word means a different story, not a duplicate
    assert not is_similar_title("Nvidia faces export probe", "Nvidia faces antitrust probe")


def test_dedupe_keeps_richest_copy() -> None:
    a = item("Nvidia stock jumps after earnings beat", "", url="https://a.com/x?utm_source=z")
    b = item("Nvidia stock jumps after earnings beat", "Longer summary with detail", url="https://b.com/y")
    c = item("Totally different story about AMD", "", url="https://a.com/x")  # same URL as a
    kept, dropped = dedupe([a, b, c])
    assert dropped == 2
    assert [k.summary for k in kept] == ["Longer summary with detail"]


def test_relevance_headline_beats_body_and_roundups_score_low() -> None:
    al = ["NVIDIA"]
    about = item("NVIDIA unveils new chip", "details")
    mentioned = item("Chip stocks rally", "NVIDIA among gainers")
    roundup = item("Markets today", "Stocks mixed", ticker="NVDA", related=["NVDA"] + [f"T{i}" for i in range(9)])
    unrelated = item("Oil prices slide", "Crude falls", hours_ago=200)
    s = lambda it: relevance_score(it, "NVDA", al, NOW)
    assert s(about) > s(mentioned) > s(unrelated)
    assert s(unrelated) == 0
    assert s(roundup) >= 2  # fetched for NVDA: kept, but ranked below genuinely company-specific items
    assert s(roundup) < s(about)


def test_short_tickers_need_the_company_name() -> None:
    # "C" is Citigroup, but a bare "C" in a headline is meaningless without the company name
    noise = item("Plan C for the markets", "A or C?")
    real = item("Citigroup raises dividend", "")
    assert relevance_score(noise, "C", ["Citigroup"], NOW) == 1  # recency only
    assert relevance_score(real, "C", ["Citigroup"], NOW) >= 3


def test_select_items_assigns_ids_newest_first_and_counts() -> None:
    items = [
        item("NVIDIA announces buyback", hours_ago=10),
        item("NVIDIA announces buyback program", hours_ago=9, url="https://x.com/2"),  # near-duplicate
        item("NVIDIA faces export probe", hours_ago=2),
        item("Weather in Paris", hours_ago=1),
    ]
    sel, irrelevant, dups = select_items(items, "NVDA", "NVIDIA Corporation", NOW, max_items=5)
    assert [i.id for i in sel] == ["N1", "N2"]
    assert [i.headline for i in sel] == ["NVIDIA faces export probe", "NVIDIA announces buyback"]  # ties keep the earliest report
    assert (irrelevant, dups) == (1, 1)


FINNHUB_PAYLOAD = json.dumps([
    {"category": "company", "datetime": int((NOW - timedelta(hours=2)).timestamp()), "headline": "NVIDIA wins deal",
     "id": 1, "related": "NVDA", "source": "Yahoo", "summary": "Big order.", "url": "https://finnhub.io/api/news?id=a"},
    {"category": "company", "datetime": int((NOW - timedelta(days=30)).timestamp()), "headline": "Old news",
     "id": 2, "related": "NVDA", "source": "Yahoo", "summary": "", "url": "https://finnhub.io/api/news?id=b"},
    {"headline": "malformed row without url"},
]).encode()


def test_finnhub_parses_filters_window_and_sends_key_in_header_not_url() -> None:
    seen = {}

    def fake_get(url: str, headers: dict[str, str]) -> bytes:
        seen["url"], seen["headers"] = url, headers
        return FINNHUB_PAYLOAD

    p = FinnhubNews("SECRETKEY", http_get=fake_get)
    items = p.fetch("NVDA", NOW - timedelta(days=7), NOW)
    assert [i.headline for i in items] == ["NVIDIA wins deal"]
    assert items[0].related == ["NVDA"] and items[0].source == "Yahoo"
    assert "SECRETKEY" not in seen["url"] and seen["headers"]["X-Finnhub-Token"] == "SECRETKEY"
    assert "symbol=NVDA" in seen["url"]


def test_finnhub_error_payload_raises() -> None:
    p = FinnhubNews("k", http_get=lambda u, h: b'{"error":"API limit reached"}')
    with pytest.raises(NewsUnavailable, match="API limit"):
        p.fetch("NVDA", NOW - timedelta(days=1), NOW)


RSS = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Fresh &amp; relevant</title><link>https://r.com/1</link>
<description>&lt;p&gt;Hello &lt;b&gt;world&lt;/b&gt;&lt;/p&gt;</description>
<pubDate>{(NOW - timedelta(hours=1)).strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate></item>
<item><title>Ancient</title><link>https://r.com/2</link>
<pubDate>Thu, 03 Jul 2025 12:36:00 GMT</pubDate></item>
<item><title>No link or date</title></item>
</channel></rss>""".encode()


def test_rss_parses_strips_html_and_drops_old_or_incomplete() -> None:
    p = RssNews("feed", "https://x.com/{symbol}.xml", http_get=lambda u, h: RSS)
    assert p.per_ticker
    (it,) = p.fetch("NVDA", NOW - timedelta(days=7), NOW)
    assert it.headline == "Fresh & relevant" and it.summary == "Hello world" and it.ticker == "NVDA"
    assert not RssNews("g", "https://x.com/general.xml").per_ticker


def test_rss_unreadable_feed_raises() -> None:
    p = RssNews("feed", "https://x.com/f.xml", http_get=lambda u, h: b"<html>not a feed")
    with pytest.raises(NewsUnavailable):
        p.fetch(None, NOW - timedelta(days=1), NOW)


class StubProvider:
    def __init__(self, items: list[NewsItem], name: str = "stub", per_ticker: bool = True):
        self.items, self.name, self.per_ticker, self.calls, self.fail = items, name, per_ticker, 0, False

    def fetch(self, symbol, since, until):
        self.calls += 1
        if self.fail:
            raise NewsUnavailable("HTTP 429 from stub")
        return self.items


def test_service_caches_then_falls_back_to_stale_with_issue() -> None:
    stub = StubProvider([item("NVIDIA announces buyback"), item("NVIDIA faces export probe", hours_ago=1)])
    svc = NewsService([stub], Store(":memory:"), ttl=timedelta(minutes=15))
    b1 = svc.collect("NVDA", "NVDA", "NVIDIA Corporation", now=NOW)
    b2 = svc.collect("NVDA", "NVDA", "NVIDIA Corporation", now=NOW)
    assert stub.calls == 1 and len(b1.items) == len(b2.items) == 2  # second call served from cache
    assert b1.issues == []

    svc.ttl = timedelta(0)  # expire, then make the provider fail
    stub.fail = True
    b3 = svc.collect("NVDA", "NVDA", "NVIDIA Corporation", now=NOW)
    assert len(b3.items) == 2
    assert any("STALE" in i and "429" in i for i in b3.issues)


def test_service_reports_empty_results_instead_of_pretending() -> None:
    stub = StubProvider([])
    stub.fail = True
    b = NewsService([stub], Store(":memory:")).collect("NVDA", "NVDA", "NVIDIA", now=NOW)
    assert b.items == []
    assert any("429" in i for i in b.issues) and any("No relevant news" in i for i in b.issues)


def test_general_feed_items_are_filtered_by_company_name() -> None:
    general = StubProvider([item("NVIDIA shares rise"), item("Bank of England holds rates")], "g", per_ticker=False)
    b = NewsService([general], Store(":memory:")).collect("NVDA", "NVDA", "NVIDIA Corporation", now=NOW)
    assert [i.headline for i in b.items] == ["NVIDIA shares rise"]
    assert b.dropped_irrelevant == 1
