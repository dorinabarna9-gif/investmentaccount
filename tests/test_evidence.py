"""Evidence pack: computed fundamentals and valuation, reverse DCF, and what is (not) included."""

from datetime import UTC, date, datetime

import pandas as pd
import pytest
from fakes import bars_from_close

from portfolio_agent.news.models import NewsBundle, NewsItem
from portfolio_agent.providers.base import Financials, PriceHistory
from portfolio_agent.reco.engine import Flag, PositionFacts
from portfolio_agent.reco.evidence import build_evidence, implied_growth

T = datetime(2026, 11, 30, tzinfo=UTC)


def test_reverse_dcf_round_trip() -> None:
    fcf, g, r, gt = 100.0, 0.10, 0.09, 0.025
    ev, f = 0.0, fcf
    for t in range(1, 11):
        f *= 1 + g
        ev += f / (1 + r) ** t
    ev += f * (1 + gt) / (r - gt) / (1 + r) ** 10
    assert implied_growth(ev, fcf) == pytest.approx(0.10, abs=1e-6)
    assert implied_growth(1000, -5) is None


def _fin() -> Financials:
    years = ["2023-12-31", "2024-12-31", "2025-12-31"]
    a = {"revenue": dict(zip(years, [100e9, 120e9, 144e9])), "operating_income": dict(zip(years, [30e9, 37e9, 45e9])),
         "net_income": dict(zip(years, [20e9, 25e9, 30e9])), "free_cash_flow": dict(zip(years, [18e9, 24e9, 33e9])),
         "cash": {"2025-12-31": 50e9}, "total_debt": {"2025-12-31": 10e9}, "equity": {"2025-12-31": 120e9},
         "shares_outstanding": dict(zip(years, [10e9, 9.8e9, 9.6e9]))}
    q = {"revenue": {"2025-03-31": 33e9, "2025-06-30": 35e9, "2025-09-30": 37e9, "2025-12-31": 39e9, "2026-03-31": 41e9}}
    return Financials(symbol="QUAL", source="fake", fetched_at=T, currency="USD", annual=a, quarterly=q,
                      estimates={"eps_trend": {"+1y": {"current": 3.4, "90daysAgo": 3.1}}})


def test_evidence_pack_computes_and_labels() -> None:
    idx = pd.bdate_range("2021-01-01", "2026-11-30")
    close = pd.Series(50.0, index=idx)
    hist = PriceHistory("QUAL", "USD", "fake", T, bars_from_close(close))
    f = PositionFacts(ticker="QUAL", price=50.0, price_as_of=date(2026, 11, 30), weight=0.3, pnl_vs_cost=-0.4,
                      currency="USD")
    news = NewsBundle(ticker="QUAL", company="Quality", items=[NewsItem(
        id="N1", headline="Quality wins contract", source="Wire", provider="t", url="u", published_at=T, fetched_at=T)])
    ev, gaps = build_evidence(f, [Flag("large_drawdown", "review", "-30.0% from its 52-week high")], hist, hist,
                              None, _fin(), news)
    by_kind = {e.kind for e in ev}
    assert {"P", "D", "E", "N", "M"} <= by_kind
    text = " | ".join(e.text for e in ev)
    assert "CAGR +20.0%" in text and "operating 31.2%" in text and "Reverse DCF" in text
    assert "FY2024 end: P/S" in text and "+24.2% vs the same quarter" in text
    assert "3.40 now vs 3.10" in text
    assert "-40" not in text and "weight" not in text.lower()  # cost basis and size never included
    assert any("no company profile" in g for g in gaps)


def test_weight_only_shared_when_allowed() -> None:
    f = PositionFacts(ticker="X", weight=0.3)
    ev, _ = build_evidence(f, [], None, None, None, None, None, share_weight=True)
    assert any("Position weight 30.0%" in e.text for e in ev)
    _, gaps = build_evidence(f, [], None, None, None, None, None)
    assert "no price history" in gaps and any("no financial statements" in g for g in gaps)
