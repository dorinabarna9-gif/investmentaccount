"""Investor profile, target/risk fit, historical stress and review flags."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from portfolio_agent.portfolio.metrics import RiskMetrics
from portfolio_agent.portfolio.stress import SCENARIOS, Scenario, run_scenario, window_return
from portfolio_agent.portfolio.targets import (
    downside_findings,
    profile_consistency,
    required_vol,
    review_flags,
    risk_vs_target,
    target_progress,
)
from portfolio_agent.profile import InvestorProfile, Limits, load_profile, parse_range

ROOT = Path(__file__).resolve().parent.parent


def test_parse_range() -> None:
    assert parse_range("12-20%", percent=True) == (0.12, 0.20)
    assert parse_range("1-3") == (1, 3)
    assert parse_range("5") == (5, 5)
    with pytest.raises(ValueError):
        parse_range("20-12")
    with pytest.raises(ValueError):
        parse_range("lots")


def test_committed_profile_loads() -> None:
    p = load_profile(ROOT / "investor_profile.yaml")
    assert p.investor.capital_eur == 10000
    assert p.objectives.target_range == (0.12, 0.20)
    assert p.objectives.horizon_range == (1, 3)
    assert p.risk.max_drawdown == 0.30
    assert p.style.preferred_themes == ["technology_ai", "healthcare"]
    assert p.behaviour.on_sharp_drop == "warn_and_let_user_decide"


def _risk(vol: float, dd: float = -0.2, r1y: float | None = 0.10) -> RiskMetrics:
    ts = pd.Timestamp("2026-11-30")
    return RiskMetrics(start=ts, end=ts, observations=250, volatility_ann=vol, max_drawdown=dd, sharpe=None,
                       beta=1.0, correlation_to_benchmark=None, risk_free_rate=0.02,
                       returns={"1Y": r1y, "YTD": 0.05}, benchmark_returns={})


def test_target_progress_is_descriptive_only() -> None:
    f = target_progress(_risk(0.2, r1y=0.10), (0.12, 0.20))
    assert "below the range" in f[0].text
    assert all(x.level == "info" for x in f)
    assert "aspiration" not in f[0].text and "chase" in f[-1].text
    assert target_progress(None, (0.12, 0.2))[0].level == "info"


def test_risk_vs_target_low_ok_high() -> None:
    lim = Limits()  # sharpe 0.4, rf 2%: vol 10% -> 6%, vol 30% -> 14%, vol 60% -> 26%
    low = risk_vs_target(_risk(0.10), (0.12, 0.20), 0.02, lim)[0]
    assert low.level == "info" and "LOW" in low.text and "no reason to add risk" in low.text
    assert risk_vs_target(_risk(0.30), (0.12, 0.20), 0.02, lim)[0].level == "ok"
    high = risk_vs_target(_risk(0.60), (0.12, 0.20), 0.02, lim)[0]
    assert high.level == "warning" and "HIGH" in high.text
    assert required_vol(0.12, 0.02, 0.4) == pytest.approx(0.25)


def test_profile_consistency_flags_target_vs_drawdown() -> None:
    f = profile_consistency(InvestorProfile(), rf=0.02)
    assert f[0].level == "warning"
    # 12% target -> 25% vol -> x1.75 = 44% bear drawdown, vs a 30% limit.
    assert "44%" in f[0].text and "30%" in f[0].text
    # 30% / 1.75 = 17% vol -> 2% + 0.4*17.1% = 8.9% a year.
    assert "9%" in f[0].text
    calm = InvestorProfile.model_validate({"objectives": {"target_annual_return": "5-7%"}})
    assert not [x for x in profile_consistency(calm, 0.02) if x.level == "warning"]


def test_window_return_needs_coverage() -> None:
    idx = pd.bdate_range("2020-01-01", "2020-04-30")
    s = pd.Series(range(100, 100 + len(idx)), index=idx, dtype=float)
    r = window_return(s, date(2020, 2, 19), date(2020, 3, 23))
    assert r == pytest.approx(s[:"2020-03-23"].iloc[-1] / s[:"2020-02-19"].iloc[-1] - 1)
    young = s["2020-03-01":]
    assert window_return(young, date(2020, 2, 19), date(2020, 3, 23)) is None


def test_scenario_proxies_and_excludes_with_labels() -> None:
    sc = Scenario("t", date(2020, 2, 19), date(2020, 3, 23))
    idx = pd.bdate_range("2020-01-01", "2020-04-30")
    crash = pd.Series([100.0] * len(idx), index=idx)
    crash[idx >= "2020-03-01"] = 60.0  # -40%
    young = crash["2020-03-10":]
    bench = crash.copy()  # also -40%
    r = run_scenario(sc, {"OLD": 0.5, "NEW": 0.5}, {"OLD": crash, "NEW": young}, bench, {"NEW": 1.0})
    assert r.proxied == ["NEW"] and r.own_data == ["OLD"]
    assert r.portfolio_return == pytest.approx(-0.40)
    r2 = run_scenario(sc, {"OLD": 0.5, "NEW": 0.5}, {"OLD": crash, "NEW": young}, None, None)
    assert r2.missing == ["NEW"] and r2.covered_weight == pytest.approx(0.5)
    assert r2.portfolio_return == pytest.approx(-0.40)  # over the covered part only, disclosed via coverage


def test_downside_warns_above_and_near_the_tolerance() -> None:
    p = InvestorProfile()
    idx = pd.bdate_range("2020-01-01", "2022-12-31")
    def run(loss: float):
        s = pd.Series(100.0, index=idx)
        s[idx >= "2020-03-01"] = 100 * (1 - loss)
        s[idx >= "2022-03-01"] = 100 * (1 - loss)
        return [run_scenario(sc, {"A": 1.0}, {"A": s}, s) for sc in SCENARIOS]
    assert downside_findings(run(0.35), None, p)[0].level == "warning"
    assert downside_findings(run(0.27), None, p)[0].level == "review"   # >= 85% of 30%
    assert downside_findings(run(0.10), None, p)[0].level == "ok"
    off = InvestorProfile.model_validate({"risk": {"alert_if_estimated_downside_exceeds_limit": False}})
    assert downside_findings(run(0.35), None, off)[0].level == "ok"


def test_review_flags_are_reviews_never_trades() -> None:
    lim = Limits()
    f = review_flags({"NVDA": 0.45, "SPY5": 0.4, "TINY": 0.01}, {"NVDA": 4500, "SPY5": 4000, "TINY": 100},
                     {"SPY5": True}, {"Technology": 0.6}, {"USD": 0.9}, lim)
    text = " ".join(x.text for x in f)
    assert {x.level for x in f} == {"review"}
    assert "NVDA is 45%" in text and "SPY5 is 40%" not in text      # ETFs are uncapped by default
    assert "1 of 3 positions are under 300 EUR (TINY)" in text and "Technology" in text and "USD exposure" in text
    assert "sell" not in text.replace("Not a sell signal", "").lower()


def test_risk_review_end_to_end_offline() -> None:
    """A volatile USD holding that is younger than 2020 gets proxied; a plain ETF is replayed directly."""
    from datetime import UTC, datetime
    from decimal import Decimal

    import numpy as np
    from fakes import FakeProvider, geometric, profile

    from portfolio_agent.assessment import assess
    from portfolio_agent.config import AppConfig
    from portfolio_agent.models import Transaction, TxType
    from portfolio_agent.portfolio.ledger import build_portfolio
    from portfolio_agent.risk_review import build_risk_review

    def tx(day, typ, ticker, qty, amount, ccy, fx):
        return Transaction(timestamp=datetime.fromisoformat(day).replace(tzinfo=UTC), type=typ, raw_type=str(typ),
                           ticker=ticker, quantity=Decimal(qty) if qty else None, amount=Decimal(amount),
                           currency=ccy, fx_rate=Decimal(fx))

    pf = build_portfolio([
        tx("2025-01-02", TxType.CASH_TOP_UP, None, None, "2200", "USD", "1.10"),
        tx("2025-01-02", TxType.BUY, "AAA", "10", "1000", "USD", "1.10"),
        tx("2025-01-03", TxType.CASH_TOP_UP, None, None, "1500", "EUR", "1"),
        tx("2025-01-03", TxType.BUY, "ETFX", "10", "1500", "EUR", "1"),
    ])
    long_idx = pd.bdate_range("2019-06-03", "2026-11-30")
    fall = pd.Series(100.0, index=long_idx)  # a flat ETF that halves between Feb and Oct 2022
    fall[(long_idx >= "2022-03-01")] = 70.0
    fall[(long_idx >= "2022-11-01")] = 100.0
    bench = fall.copy() * 50
    fake = FakeProvider(
        {"AAA": (geometric(100, 0.0006, 400), "USD"), "ETFX.DE": (fall, "EUR"),
         "EURUSD=X": (pd.Series(1.1, index=long_idx), "USD"), "^GSPC": (bench, "USD")},
        {"AAA": profile("AAA", quote_type="EQUITY", sector="Technology"), "ETFX.DE": profile("ETFX.DE", quote_type="ETF")},
    )
    cfg = AppConfig()
    now = datetime(2026, 11, 30, 23, tzinfo=UTC)
    a = assess(pf, cfg, fake, now=now, include_macro=False)
    rr = build_risk_review(pf, cfg, fake, a, now=now)
    s2022 = next(s for s in rr.scenarios if "2022" in s.scenario.name)
    assert s2022.own_data == ["ETFX"] and s2022.proxied == ["AAA"]
    assert rr.progress and rr.fit and rr.downside and rr.consistency
    assert rr.downside[0].level in {"ok", "review", "warning"}
    assert not np.isnan(s2022.portfolio_return)


def test_proxy_uses_the_holdings_own_beta_not_the_portfolios() -> None:
    from portfolio_agent.portfolio.stress import holding_betas

    idx = pd.bdate_range("2023-01-02", "2024-12-31")
    rng = pd.Series(range(len(idx)), index=idx, dtype=float)
    bench = 100 * (1 + 0.01 * (rng % 3 - 1)).cumprod()
    etf = 100 * (1 + 0.01 * (rng % 3 - 1)).cumprod()       # tracks the index: beta 1
    lever = 100 * (1 + 0.02 * (rng % 3 - 1)).cumprod()     # moves twice as much: beta 2
    young = etf.iloc[-50:]                                   # too little history: no beta, falls back to 1.0
    b = holding_betas({"ETF": etf, "LEV": lever, "YOUNG": young}, bench)
    assert b["ETF"] == pytest.approx(1.0) and b["LEV"] == pytest.approx(2.0) and "YOUNG" not in b


def test_structure_flags_show_capital_gap_and_stock_count() -> None:
    from portfolio_agent.portfolio.targets import structure_flags

    p = InvestorProfile()
    vals = {f"S{i}": 100.0 for i in range(10)} | {"ETF1": 3000.0}
    f = structure_flags(vals, {"ETF1": True}, p)
    text = " ".join(x.text for x in f)
    assert "4,000 of 10,000 EUR planned: 6,000 still to add" in text
    assert "10 single stocks against a structure of 5-8" in text
    assert structure_flags({"A": 5000.0, "B": 5000.0}, {}, p)[0].level == "info"  # 2 stocks: fewer than 5-8


def test_profile_reaches_the_thesis_review_as_mandate_evidence_without_capital() -> None:
    from portfolio_agent.reco import PositionFacts
    from portfolio_agent.reco.evidence import build_evidence

    p = InvestorProfile.model_validate({"style": {"exclusions": ["Tobacco"]}})
    lines = p.mandate_lines()
    assert any("1-3 years" in x for x in lines) and any("12%-20%" in x for x in lines)
    assert any("30%" in x for x in lines) and any("Tobacco" in x for x in lines)
    assert not any("10,000" in x or "10000" in x for x in lines)  # capital is never sent
    f = PositionFacts(ticker="AAA", weight=0.1, pnl_vs_cost=None, price=None, price_as_of=None, price_stale=False,
                      trend=None, rsi14=None, from_52w_high=None)
    items, _ = build_evidence(f, [], None, None, None, None, None, mandate=lines)
    m = [e for e in items if e.kind == "M"]
    assert [e.text for e in m] == lines and all(e.source == "investor_profile.yaml" for e in m)
