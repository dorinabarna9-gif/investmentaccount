"""News data types. Every item keeps its source, URL and timestamps so each claim can be cited."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class NewsItem(BaseModel):
    id: str = ""  # "N1", "N2", ... assigned after filtering; the citation handle used by summaries
    ticker: str | None = None  # the holding this item was fetched for (None for general market feeds)
    headline: str
    summary: str = ""
    source: str  # publisher as the provider reports it (e.g. "Reuters")
    provider: str  # where we got it (finnhub, nasdaq-rss, ...)
    url: str
    published_at: datetime
    fetched_at: datetime
    related: list[str] = Field(default_factory=list)  # tickers the provider tagged, if any
    relevance: float = 0.0

    @property
    def text(self) -> str:
        return f"{self.headline}. {self.summary}".strip()


class NewsBundle(BaseModel):
    ticker: str
    company: str | None
    items: list[NewsItem]  # filtered, deduplicated, ranked, with ids assigned
    fetched: int = 0  # raw items fetched across providers
    dropped_irrelevant: int = 0
    dropped_duplicates: int = 0
    issues: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    generated_at: datetime | None = None
