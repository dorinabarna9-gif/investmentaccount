"""Configuration: secrets come from .env (pydantic-settings); everything else from config.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import AliasChoices, BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from portfolio_agent.news.providers import DEFAULT_RSS_GENERAL, DEFAULT_RSS_PER_TICKER
from portfolio_agent.portfolio.corporate_actions import SpinOff
from portfolio_agent.profile import InvestorProfile, Limits, load_profile


class Secrets(BaseSettings):
    """API keys. Read from the environment or `.env` only, and never written to logs or reports."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ANTHROPIC_API_KEY, or AGENT_ANTHROPIC_KEY (the name used in cloud environments, where ANTHROPIC_API_KEY
    # would collide with the session's own credentials).
    anthropic_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("anthropic_api_key", "agent_anthropic_key"))
    finnhub_api_key: SecretStr | None = None
    newsapi_key: SecretStr | None = None
    alphavantage_api_key: SecretStr | None = None
    twelvedata_api_key: SecretStr | None = None
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: SecretStr | None = None
    fred_api_key: SecretStr | None = None
    fmp_api_key: SecretStr | None = None
    # SEC EDGAR requires a declared identity: "name contact-email". Sent only to sec.gov.
    sec_user_agent: SecretStr | None = None


class PortfolioSource(BaseModel):
    # One file or several: e.g. the Revolut CSV plus an opening-positions YAML for holdings
    # bought before the statement's first row.
    path: str | list[str] = "data/statement.csv"
    format: Literal["auto", "revolut", "yaml"] = "auto"

    @property
    def paths(self) -> list[str]:
        return [self.path] if isinstance(self.path, str) else list(self.path)


class RevolutOptions(BaseModel):
    fx_rate_convention: Literal["quote_per_base", "base_per_quote"] = "quote_per_base"
    # Old ticker → new ticker. Revolut has no row for ticker changes.
    ticker_renames: dict[str, str] = Field(default_factory=dict)
    # Spin-offs and similar events missing from the statement.
    corporate_actions: list[SpinOff] = Field(default_factory=list)


class TaxOptions(BaseModel):
    holding_period_thresholds_days: list[int] = Field(default_factory=lambda: [365, 730])
    lookahead_days: int = 30


class AlertOptions(BaseModel):
    channel: Literal["telegram", "terminal"] = "telegram"
    cooldown_hours: float = 24  # the same alert is not re-sent within this time
    report_dir: str = "reports"
    watch_interval_minutes: int = 60


class MarketDataOptions(BaseModel):
    provider: str = "yfinance"
    db_path: str = "data/agent.db"
    lookback_days: int = 365
    history_ttl_minutes: int = 30
    profile_ttl_hours: int = 24
    max_price_age_days: int = 4  # older prices are flagged STALE (covers weekends + a holiday)


class NewsOptions(BaseModel):
    lookback_days: int = 7
    max_items_per_ticker: int = 8
    cache_ttl_minutes: int = 15
    use_finnhub: bool = True  # needs FINNHUB_API_KEY in .env
    # Company-specific RSS feeds ({symbol} is replaced) and general market feeds. Add or remove freely.
    rss_per_ticker: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_RSS_PER_TICKER))
    rss_general: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_RSS_GENERAL))


class LLMOptions(BaseModel):
    # Bulk work (summarising news) uses a small model. The final assessment (Phase 4) can use a larger one.
    summary_model: str = "claude-haiku-5-5"
    max_tokens: int = 4000
    # Thesis reviews (decisions). Opus with adaptive thinking; effort low|medium|high|xhigh|max.
    review_model: str = "claude-opus-5-5"
    review_effort: str = "high"
    review_max_tokens: int = 32000
    # Analyst panel: financial health, news and market trends agents brief and debate before each thesis
    # review. About 6 extra calls per reviewed holding; set panel: false to use the single reviewer only.
    panel: bool = True
    panel_model: str = "claude-sonnet-5-5"
    panel_max_tokens: int = 8000
    # Position weights are never sent to the model unless you turn this on. Amounts, quantities and your
    # cost basis are never sent at all.
    share_position_sizes: bool = False


class ResearchOptions(BaseModel):
    sources_path: str = "sources.yaml"  # the source registry


class AppConfig(BaseModel):
    base_currency: str = "EUR"
    news: NewsOptions = Field(default_factory=NewsOptions)
    llm: LLMOptions = Field(default_factory=LLMOptions)
    research: ResearchOptions = Field(default_factory=ResearchOptions)
    market_data: MarketDataOptions = Field(default_factory=MarketDataOptions)
    # Revolut ticker → provider symbol, e.g. {SAP: SAP.DE}. Pinned entries skip auto-resolution.
    symbols: dict[str, str] = Field(default_factory=dict)
    # Annual risk-free rate for Sharpe, as a fraction. An assumption; set it to the current EUR rate.
    risk_free_rate: float = 0.02
    portfolio: PortfolioSource = Field(default_factory=PortfolioSource)
    revolut: RevolutOptions = Field(default_factory=RevolutOptions)
    # Where the investor profile lives (relative to this config file). The profile, not config.yaml,
    # decides risk limits, targets and behaviour; `profile` is filled in by load_config.
    profile_path: str = "investor_profile.yaml"
    profile: InvestorProfile = Field(default_factory=InvestorProfile)
    tax: TaxOptions = Field(default_factory=TaxOptions)
    alerts: AlertOptions = Field(default_factory=AlertOptions)
    benchmark: str = "^GSPC"
    watchlist: list[str] = Field(default_factory=list)

    @property
    def risk(self) -> Limits:
        """Review thresholds, owned by the investor profile."""
        return self.profile.limits


def load_config(path: str | Path | None = "config.yaml") -> AppConfig:
    """Load config.yaml (defaults if absent) and the investor profile that sits next to it."""
    if path is None:
        return AppConfig()
    p = Path(path)
    raw = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    moved = sorted({"profile", "risk"} & raw.keys())
    if moved:
        raise ValueError(f"{p}: `{'`, `'.join(moved)}` moved to investor_profile.yaml (the single source of "
                         "truth for risk limits and preferences). Remove it from config.yaml.")
    cfg = AppConfig.model_validate(raw)
    profile_file = Path(cfg.profile_path)
    if not profile_file.is_absolute():
        profile_file = p.parent / profile_file
    return cfg.model_copy(update={"profile": load_profile(profile_file)})
