"""Relevance scoring, deduplication and ranking of raw news items. Pure functions, fully testable."""

from __future__ import annotations

import difflib
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from portfolio_agent.news.models import NewsItem

_SUFFIXES = {"inc", "inc.", "corp", "corp.", "corporation", "co", "co.", "company", "holdings", "holding",
             "ltd", "ltd.", "limited", "plc", "group", "incorporated", "sa", "nv", "ag", "se", "the"}
_TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "source", "fbclid"}
_STOP = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "as", "is", "at", "by", "with", "from", "its"}
MIN_SCORE = 2.0


def normalize_url(url: str) -> str:
    p = urlparse(url.strip())
    q = [(k, v) for k, v in parse_qsl(p.query) if k.lower() not in _TRACKING]
    return urlunparse((p.scheme.lower(), p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), "",
                       urlencode(q), ""))


def _title_tokens(title: str) -> frozenset[str]:
    words = re.findall(r"[a-z0-9$%.]+", title.lower())
    return frozenset(w.strip(".") for w in words if w.strip(".") and w not in _STOP)


def is_similar_title(a: str, b: str) -> bool:
    ta, tb = _title_tokens(a), _title_tokens(b)
    if not ta or not tb:
        return False
    jaccard = len(ta & tb) / len(ta | tb)
    if jaccard >= 0.8:
        return True
    if jaccard < 0.5:
        return False
    return difflib.SequenceMatcher(None, " ".join(sorted(ta)), " ".join(sorted(tb))).ratio() >= 0.85


def company_aliases(name: str | None) -> list[str]:
    """'NVIDIA Corporation' → ['NVIDIA']; 'Amazon.com, Inc.' → ['Amazon.com', 'Amazon']."""
    if not name:
        return []
    words = [w for w in re.split(r"[\s,]+", name.strip()) if w]
    while words and words[-1].lower() in _SUFFIXES:
        words.pop()
    base = " ".join(words)
    out = [base] if len(base) >= 3 else []
    if base.lower().endswith(".com") and len(base) > 7:
        out.append(base[:-4])
    return out


def _has_word(text: str, word: str, case_sensitive: bool = False) -> bool:
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(word)}(?![A-Za-z0-9])", text, flags) is not None


def relevance_score(item: NewsItem, ticker: str, aliases: list[str], now: datetime) -> float:
    """How likely this item is *about* the company. Threshold: MIN_SCORE.

    Signals: the company name or ticker in the headline (strongest), in the summary, a
    company-specific feed, an exclusive provider tag, and recency. Tickers shorter than 3
    letters ("C", "GS") only count together with the company name, because they match ordinary words.
    """
    score = 0.0
    head, body = item.headline, item.summary
    if any(_has_word(head, a) for a in aliases):
        score += 3
    elif any(_has_word(body, a) for a in aliases):
        score += 1
    if len(ticker) >= 3:
        if _has_word(head, ticker, True) or _has_word(head, "$" + ticker, True):
            score += 3
        elif _has_word(body, ticker, True):
            score += 1
    if item.ticker == ticker:  # fetched from a company-specific feed
        score += 2
    if ticker in item.related:
        score += 2 if len(item.related) <= 3 else 0.5  # long related lists are market roundups
    if now - item.published_at <= timedelta(hours=48):
        score += 1
    return score


def dedupe(items: list[NewsItem]) -> tuple[list[NewsItem], int]:
    """Drop repeated URLs and near-identical headlines. Keeps the richest copy (longest summary)."""
    kept: list[NewsItem] = []
    seen_urls: dict[str, int] = {}
    dropped = 0
    for it in sorted(items, key=lambda i: (-len(i.summary), i.published_at)):
        nu = normalize_url(it.url)
        if nu in seen_urls:
            dropped += 1
            continue
        seen_urls[nu] = len(kept)  # remember every URL seen: the same URL is the same article
        if any(is_similar_title(it.headline, k.headline) for k in kept):
            dropped += 1
            continue
        kept.append(it)
    return kept, dropped


def select_items(items: list[NewsItem], ticker: str, name: str | None, now: datetime, max_items: int = 8,
                 min_score: float = MIN_SCORE) -> tuple[list[NewsItem], int, int]:
    """Filter by relevance, dedupe, rank, and assign citation ids N1..Nk.

    Returns (selected, dropped_irrelevant, dropped_duplicates).
    """
    aliases = company_aliases(name)
    scored = []
    for it in items:
        s = relevance_score(it, ticker.upper(), aliases, now)
        if s >= min_score:
            scored.append(it.model_copy(update={"relevance": s}))
    irrelevant = len(items) - len(scored)
    unique, dups = dedupe(scored)
    ranked = sorted(unique, key=lambda i: (-i.relevance, -i.published_at.timestamp()))[:max_items]
    ranked.sort(key=lambda i: -i.published_at.timestamp())  # newest first for reading
    return [it.model_copy(update={"id": f"N{n}"}) for n, it in enumerate(ranked, start=1)], irrelevant, dups
