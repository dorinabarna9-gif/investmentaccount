"""Settings: edit the investor profile, replace the statement, Telegram status. Every write is validated first."""

from __future__ import annotations

import os
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from portfolio_agent.config import Secrets, load_config
from portfolio_agent.ingest.common import ParseError
from portfolio_agent.profile import InvestorProfile, Limits, load_profile, parse_range
from portfolio_agent.services.context import config_path, load_portfolio, profile_path

THEMES = ["technology_ai", "healthcare", "semiconductors", "software", "cybersecurity", "clean_energy",
          "financials", "consumer", "industrials", "defence", "infrastructure", "biotech"]


class ProfileForm(BaseModel):
    """The fields the Settings page edits. Everything else in the YAML is kept as is."""

    capital_eur: float = Field(gt=0)
    target_low_pct: float = Field(ge=0, le=100)
    target_high_pct: float = Field(ge=0, le=100)
    horizon_low_years: float = Field(gt=0, le=30)
    horizon_high_years: float = Field(gt=0, le=30)
    max_drawdown_pct: float = Field(gt=0, le=100)
    alert_on_downside: bool = True
    preferred_themes: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)


def _fmt(x: float) -> str:
    return f"{x:g}"


def profile_form(p: InvestorProfile) -> ProfileForm:
    lo, hi = p.objectives.target_range
    h_lo, h_hi = p.objectives.horizon_range
    return ProfileForm(capital_eur=p.investor.capital_eur, target_low_pct=round(lo * 100, 2),
                       target_high_pct=round(hi * 100, 2), horizon_low_years=h_lo, horizon_high_years=h_hi,
                       max_drawdown_pct=p.risk.max_tolerated_drawdown_pct,
                       alert_on_downside=p.risk.alert_if_estimated_downside_exceeds_limit,
                       preferred_themes=p.style.preferred_themes, exclusions=p.style.exclusions)


def read_profile() -> tuple[InvestorProfile, ProfileForm, Path]:
    path = profile_path()
    p = load_profile(path)
    return p, profile_form(p), path


def save_profile(form: ProfileForm) -> InvestorProfile:
    if form.target_low_pct > form.target_high_pct or form.horizon_low_years > form.horizon_high_years:
        raise ValueError("Ranges must run low to high")
    path = profile_path()
    current = load_profile(path)
    data = current.model_dump(exclude={"limits"})
    data["investor"]["capital_eur"] = form.capital_eur
    data["objectives"]["target_annual_return"] = f"{_fmt(form.target_low_pct)}-{_fmt(form.target_high_pct)}%"
    data["objectives"]["horizon_years"] = f"{_fmt(form.horizon_low_years)}-{_fmt(form.horizon_high_years)}"
    data["risk"]["max_tolerated_drawdown_pct"] = form.max_drawdown_pct
    data["risk"]["alert_if_estimated_downside_exceeds_limit"] = form.alert_on_downside
    data["style"]["preferred_themes"] = form.preferred_themes
    data["style"]["exclusions"] = [x.strip().upper() for x in form.exclusions if x.strip()]
    overrides = current.limits.model_dump(exclude_defaults=True)
    if overrides:
        data["limits"] = overrides
    new = InvestorProfile.model_validate(data)  # validate before touching the file
    parse_range(new.objectives.target_annual_return, percent=True)
    if path.exists():
        shutil.copy2(path, path.with_suffix(".yaml.bak"))
    path.write_text("# Edited from the web app. Previous version: investor_profile.yaml.bak\n"
                    + yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return new


class UploadResult(BaseModel):
    saved_to: str
    transactions: int
    open_positions: int
    warnings: list[str]
    backup: str | None


def replace_statement(filename: str, content: bytes) -> UploadResult:
    """Parse the upload in a temp file; only if it parses does it replace the configured statement."""
    if len(content) > 10_000_000:
        raise ValueError("File too large (10 MB max)")
    cfg = load_config(config_path())
    target = Path(next((p for p in cfg.portfolio.paths if p.lower().endswith(".csv")), "data/statement.csv"))
    suffix = Path(filename).suffix.lower() or ".csv"
    if suffix != ".csv":
        raise ValueError("Upload the Revolut account statement as CSV")
    with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as tmp:
        tmp.write(content)
        tmp_path = Path(tmp.name)
    try:
        others = [p for p in cfg.portfolio.paths if Path(p) != target]
        pf = load_portfolio(cfg, paths=[str(tmp_path), *others])
    except (ParseError, ValueError, KeyError) as exc:
        tmp_path.unlink(missing_ok=True)
        raise ValueError(f"Could not read this file as a Revolut statement: {exc}") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if target.exists():
        backup = str(target.with_name(f"{target.stem}.{datetime.now(UTC):%Y%m%d-%H%M%S}.bak.csv"))
        shutil.copy2(target, backup)
    shutil.move(tmp_path, target)
    return UploadResult(saved_to=str(target), transactions=pf.transaction_count,
                        open_positions=len(pf.open_positions()),
                        warnings=[w.message for w in pf.warnings if not w.info][:20], backup=backup)


class TelegramStatus(BaseModel):
    bot_token_set: bool
    chat_id_set: bool
    channel: str


def telegram_status() -> TelegramStatus:
    s = Secrets()
    return TelegramStatus(bot_token_set=s.telegram_bot_token is not None, chat_id_set=s.telegram_chat_id is not None,
                          channel=load_config(config_path()).alerts.channel)


class KeysStatus(BaseModel):
    anthropic: bool
    finnhub: bool
    telegram: bool
    app_secret: bool


def keys_status() -> KeysStatus:
    s = Secrets()
    return KeysStatus(anthropic=s.anthropic_api_key is not None, finnhub=s.finnhub_api_key is not None,
                      telegram=s.telegram_bot_token is not None and s.telegram_chat_id is not None,
                      app_secret=bool(os.environ.get("APP_SECRET")))


__all__ = ["THEMES", "Limits", "ProfileForm", "read_profile", "replace_statement", "save_profile", "telegram_status"]
