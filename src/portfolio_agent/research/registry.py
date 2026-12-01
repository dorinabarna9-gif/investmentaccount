"""Load `sources.yaml`: which sources exist, how reliable they are, and how to access them politely."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, Field

from portfolio_agent.config import Secrets


class Source(BaseModel):
    id: str = ""
    type: str
    tier: int
    base_url: str | None = None
    rate_limit_per_sec: float = 1.0
    cache_ttl_hours: float = 24
    daily_limit: int | None = None
    key_env: str | None = None
    needs: list[str] = Field(default_factory=list)
    terms: str = ""


class Registry(BaseModel):
    sources: dict[str, Source]
    publishers: dict[str, int] = Field(default_factory=dict)
    ir_pages: dict[str, str] = Field(default_factory=dict)

    def get(self, source_id: str) -> Source:
        return self.sources[source_id]

    def setting(self, name: str) -> str | None:
        """A required value (API key, SEC contact) from the environment or .env. Never logged."""
        if os.environ.get(name):
            return os.environ[name]
        v = getattr(Secrets(), name.lower(), None)
        return v.get_secret_value() if v is not None else None

    def missing(self, source_id: str) -> list[str]:
        s = self.get(source_id)
        need = list(s.needs) + ([s.key_env] if s.key_env else [])
        return [n for n in need if not self.setting(n)]

    def publisher_tier(self, url_or_name: str, default: int = 3) -> int:
        host = urlparse(url_or_name).netloc.lower() or url_or_name.lower()
        host = host.removeprefix("www.")
        for domain, tier in self.publishers.items():
            if host == domain or host.endswith("." + domain) or domain in host:
                return tier
        return default


def load_registry(path: str | Path = "sources.yaml") -> Registry:
    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {"sources": {}}
    reg = Registry.model_validate(raw)
    for sid, s in reg.sources.items():
        s.id = sid
    return reg
