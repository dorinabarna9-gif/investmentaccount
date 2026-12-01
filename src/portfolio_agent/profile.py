"""The investor profile: the single source of truth for what "suitable" means.

`investor_profile.yaml` holds the user's own statements. Numbers the user did not state (position caps,
drop thresholds, the minimum trade size) live in `Limits` below as clearly labelled defaults, and can be
overridden under an optional `limits:` key. Nothing else in the code base hard-codes a risk number.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

_RANGE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*%?\s*$")


def parse_range(text: str | int | float, *, percent: bool = False) -> tuple[float, float]:
    """'12-20%' → (0.12, 0.20) with percent=True; '1-3' → (1, 3). A single number gives (n, n)."""
    if isinstance(text, (int, float)):
        lo = hi = float(text)
    else:
        m = _RANGE.match(text)
        if not m:
            try:
                lo = hi = float(str(text).strip().rstrip("%"))
            except ValueError:
                raise ValueError(f"cannot read a range from {text!r} (expected e.g. '12-20%')") from None
        else:
            lo, hi = float(m.group(1)), float(m.group(2))
    if lo > hi:
        raise ValueError(f"range {text!r} runs backwards")
    return (lo / 100, hi / 100) if percent else (lo, hi)


class Investor(BaseModel):
    type: str = "private individual"
    capital_eur: float = 10_000
    platform: str = "Revolut"
    base_currency: str = "EUR"


class Objectives(BaseModel):
    target_annual_return: str = "12-20%"
    target_type: str = "aspiration"
    horizon_years: str = "1-3"
    review_horizon_note: str = "Theses are built on multi-year business quality, but review against a 1-3 year window"

    @field_validator("target_annual_return", "horizon_years")
    @classmethod
    def _readable(cls, v: str) -> str:
        parse_range(v, percent=v.strip().endswith("%"))
        return v

    @property
    def target_range(self) -> tuple[float, float]:
        return parse_range(self.target_annual_return, percent=True)

    @property
    def horizon_range(self) -> tuple[float, float]:
        return parse_range(self.horizon_years)


class RiskProfile(BaseModel):
    max_tolerated_drawdown_pct: float = 30
    alert_if_estimated_downside_exceeds_limit: bool = True
    concentration_flags_are_reviews_not_trades: bool = True

    @property
    def max_drawdown(self) -> float:
        return self.max_tolerated_drawdown_pct / 100


class Style(BaseModel):
    primary: list[str] = Field(default_factory=lambda: ["quality_compounders", "growth_thematic"])
    preferred_themes: list[str] = Field(default_factory=lambda: ["technology_ai", "healthcare"])
    exclusions: list[str] = Field(default_factory=list)


class PortfolioStructure(BaseModel):
    structure: str = "5-8 individual stocks plus ETFs"
    core_quality: str = "mainly large, profitable companies"
    speculative_sleeve: str = "small allocation to higher-risk/higher-reward names, clearly labelled, sized small"
    markets: list[str] = Field(default_factory=lambda: ["US", "Europe"])
    instruments: list[str] = Field(default_factory=lambda: ["stocks", "ETFs"])


    @property
    def stock_count_range(self) -> tuple[int, int] | None:
        m = re.search(r"(\d+)\s*-\s*(\d+)", self.structure)
        return (int(m.group(1)), int(m.group(2))) if m else None


class Behaviour(BaseModel):
    on_sharp_drop: str = "warn_and_let_user_decide"
    hold_is_valid_default: bool = True
    discovery_enabled: bool = True
    decisions_driven_by: str = "thesis, valuation and news, not price or indicator rules"


class Reporting(BaseModel):
    frequency: str = "daily"
    delivery: str = "telegram"
    detail: str = "short_bullets"
    full_reports_on_demand: bool = True


class Limits(BaseModel):
    """Review thresholds. NOT stated in the user's profile: these are defaults for a 10k, 5-8 stock portfolio.

    A breach starts a review. It never produces a trade. Fractions: 0.20 = 20%.
    """

    max_position_weight: float = 0.20      # one core stock
    max_etf_weight: float | None = None    # ETFs are diversified; uncapped unless set
    max_sector_weight: float = 0.50        # a tech/AI tilt is intended, so this is loose
    max_currency_weight: float = 0.70      # warning only
    min_position_eur: float = 300          # below this a position is fragment noise on a 10k account
    assumed_sharpe: float = 0.4            # long-run reward per unit of volatility; used only to judge target fit
    bear_drawdown_per_vol: float = 1.75    # a bear-market drawdown is roughly this multiple of annual volatility
    stress_loss_buffer: float = 0.85       # warn when a stress loss reaches 85% of the tolerance, not only above it
    drop_1d: float = -0.07                 # sharp-drop alert triggers (any one)
    drop_5d: float = -0.12
    drop_from_20d_high: float = -0.15
    volume_spike_multiple: float = 2.0


class InvestorProfile(BaseModel):
    investor: Investor = Field(default_factory=Investor)
    objectives: Objectives = Field(default_factory=Objectives)
    risk: RiskProfile = Field(default_factory=RiskProfile)
    style: Style = Field(default_factory=Style)
    portfolio_structure: PortfolioStructure = Field(default_factory=PortfolioStructure)
    behaviour: Behaviour = Field(default_factory=Behaviour)
    reporting: Reporting = Field(default_factory=Reporting)
    limits: Limits = Field(default_factory=Limits)

    def summary_lines(self) -> list[str]:
        lo, hi = self.objectives.target_range
        h_lo, h_hi = self.objectives.horizon_range
        return [
            f"Capital {self.investor.capital_eur:,.0f} {self.investor.base_currency} on {self.investor.platform}",
            f"Target {lo:.0%}-{hi:.0%} a year ({self.objectives.target_type}), horizon {h_lo:g}-{h_hi:g} years",
            f"Tolerated drawdown {self.risk.max_tolerated_drawdown_pct:g}%",
        ]


def load_profile(path: str | Path) -> InvestorProfile:
    """Load investor_profile.yaml; built-in defaults mirror the file's content when it is absent."""
    p = Path(path)
    if not p.exists():
        return InvestorProfile()
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return InvestorProfile.model_validate(raw)
