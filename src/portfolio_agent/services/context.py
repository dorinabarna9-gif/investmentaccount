"""Shared plumbing: load config, portfolio, providers. No printing, no CLI types."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

from portfolio_agent.config import AppConfig, Secrets, load_config
from portfolio_agent.ingest import load_transactions
from portfolio_agent.models import Portfolio, Transaction, Warning_
from portfolio_agent.portfolio import build_portfolio
from portfolio_agent.portfolio.corporate_actions import corporate_action_transactions
from portfolio_agent.portfolio.ledger import apply_ticker_renames


def config_path() -> Path:
    return Path(os.environ.get("AGENT_CONFIG", "config.yaml"))


def profile_path(cfg_path: Path | None = None) -> Path:
    cfg_path = cfg_path or config_path()
    p = Path(load_config(cfg_path).profile_path)
    return p if p.is_absolute() else cfg_path.parent / p


def load_portfolio(cfg: AppConfig, paths: list[str] | None = None, fmt: str | None = None,
                   log: list[str] | None = None) -> Portfolio:
    """Parse every configured statement into one portfolio. Raises FileNotFoundError / ParseError."""
    txs: list[Transaction] = []
    warnings: list[Warning_] = []
    for src in paths or cfg.portfolio.paths:
        res = load_transactions(src, fmt or cfg.portfolio.format, base_currency=cfg.base_currency,
                                fx_rate_convention=cfg.revolut.fx_rate_convention)
        if log is not None:
            log.append(f"Parsed {src} as {res.detected_format}: {len(res.transactions)} transactions")
        txs += res.transactions
        warnings += [w.model_copy(update={"message": f"{Path(src).name}: {w.message}"}) for w in res.warnings]
    if cfg.revolut.ticker_renames:
        txs = apply_ticker_renames(txs, cfg.revolut.ticker_renames)
    txs += corporate_action_transactions(cfg.revolut.corporate_actions, {})
    return build_portfolio(txs, cfg.base_currency, initial_warnings=warnings)


def market_provider(cfg: AppConfig, refresh: bool = False):
    from portfolio_agent.cache import CachedProvider, Store
    from portfolio_agent.providers import get_provider

    md = cfg.market_data
    return CachedProvider(get_provider(md.provider), Store(md.db_path),
                          history_ttl=timedelta(minutes=md.history_ttl_minutes),
                          profile_ttl=timedelta(hours=md.profile_ttl_hours), refresh=refresh)


def news_service(cfg: AppConfig, refresh: bool = False, notes: list[str] | None = None):
    from portfolio_agent.cache import Store
    from portfolio_agent.news import NewsService
    from portfolio_agent.news.providers import FinnhubNews, RssNews

    providers: list = []
    key = Secrets().finnhub_api_key
    if cfg.news.use_finnhub:
        if key:
            providers.append(FinnhubNews(key.get_secret_value()))
        elif notes is not None:
            notes.append("No FINNHUB_API_KEY: Finnhub news skipped (RSS only)")
    providers += [RssNews(n, u) for n, u in {**cfg.news.rss_per_ticker, **cfg.news.rss_general}.items()]
    return NewsService(providers, Store(cfg.market_data.db_path),
                       ttl=timedelta(minutes=cfg.news.cache_ttl_minutes), refresh=refresh)


def llm_or_none(cfg: AppConfig):
    from portfolio_agent.llm import AnthropicLLM

    key = Secrets().anthropic_api_key
    return AnthropicLLM(key.get_secret_value(), cfg.llm.summary_model, cfg.llm.max_tokens) if key else None
