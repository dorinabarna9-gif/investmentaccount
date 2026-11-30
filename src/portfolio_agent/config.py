"""Configuration: secrets come from .env (pydantic-settings); everything else from config.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from portfolio_agent.portfolio.corporate_actions import SpinOff


class Secrets(BaseSettings):
    """API keys. Read from the environment or `.env` only, and never written to logs or reports."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    anthropic_api_key: SecretStr | None = None
    finnhub_api_key: SecretStr | None = None
    newsapi_key: SecretStr | None = None
    alphavantage_api_key: SecretStr | None = None
    twelvedata_api_key: SecretStr | None = None
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: SecretStr | None = None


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


class RiskRules(BaseModel):
    """Defaults for an aggressive profile with a horizon under 2 years. All percentages are fractions (0.20 = 20%)."""

    max_position_weight: float = 0.20  # single stocks only
    max_etf_weight: float | None = None  # ETFs: no cap by default (diversified funds)
    max_sector_weight: float = 0.50
    max_currency_weight: float = 0.70  # warning only
    intraday_move_alert: float = 0.05
    volume_spike_multiple: float = 2.0
    review_drawdown_from_cost: float = -0.10
    review_drawdown_from_20d_high: float = -0.10
    stop_loss_from_cost: float = -0.20
    earnings_warning_days: int = 5


class InvestorProfile(BaseModel):
    risk_tolerance: Literal["conservative", "balanced", "growth", "aggressive"] = "aggressive"
    horizon: str = "<2y"
    excluded_sectors: list[str] = Field(default_factory=list)
    excluded_tickers: list[str] = Field(default_factory=list)


class TaxOptions(BaseModel):
    holding_period_thresholds_days: list[int] = Field(default_factory=lambda: [365, 730])
    lookahead_days: int = 30


class AlertOptions(BaseModel):
    channel: Literal["telegram", "terminal"] = "telegram"


class MarketDataOptions(BaseModel):
    provider: str = "yfinance"
    db_path: str = "data/agent.db"
    lookback_days: int = 365
    history_ttl_minutes: int = 30
    profile_ttl_hours: int = 24
    max_price_age_days: int = 4  # older prices are flagged STALE (covers weekends + a holiday)


class AppConfig(BaseModel):
    base_currency: str = "EUR"
    market_data: MarketDataOptions = Field(default_factory=MarketDataOptions)
    # Revolut ticker → provider symbol, e.g. {SAP: SAP.DE}. Pinned entries skip auto-resolution.
    symbols: dict[str, str] = Field(default_factory=dict)
    # Annual risk-free rate for Sharpe, as a fraction. An assumption; set it to the current EUR rate.
    risk_free_rate: float = 0.02
    portfolio: PortfolioSource = Field(default_factory=PortfolioSource)
    revolut: RevolutOptions = Field(default_factory=RevolutOptions)
    profile: InvestorProfile = Field(default_factory=InvestorProfile)
    risk: RiskRules = Field(default_factory=RiskRules)
    tax: TaxOptions = Field(default_factory=TaxOptions)
    alerts: AlertOptions = Field(default_factory=AlertOptions)
    benchmark: str = "^GSPC"
    watchlist: list[str] = Field(default_factory=list)


def load_config(path: str | Path | None = "config.yaml") -> AppConfig:
    """Load config.yaml if it exists, otherwise use the built-in defaults."""
    if path is None:
        return AppConfig()
    p = Path(path)
    if not p.exists():
        return AppConfig()
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return AppConfig.model_validate(raw)
