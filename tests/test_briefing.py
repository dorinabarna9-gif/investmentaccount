"""Daily briefing: short, honest, and quiet when nothing needs attention."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from test_drop_alert import BUNDLE, PROFILE, event, history
from test_drop_alert import ScriptedLLM, assessment as drop_assessment

from portfolio_agent.alerts import build_alert
from portfolio_agent.alerts.state import record, split_new
from portfolio_agent.briefing import Briefing, material_items, news_lines, render_briefing
from portfolio_agent.cache.store import Store
from portfolio_agent.news.models import NewsBundle, NewsItem
from portfolio_agent.profile import InvestorProfile

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def item(i: int, headline: str) -> NewsItem:
    return NewsItem(id=f"N{i}", ticker="ACME", headline=headline, source="Wire", provider="t", url=f"https://x/{i}",
                    published_at=NOW, fetched_at=NOW)


def test_headline_filter_keeps_reports_and_drops_filler() -> None:
    items = [item(1, "Acme cuts full-year guidance after losing top customer"),
             item(2, "Is Acme Stock a Buy Before Its December Earnings Report?"),
             item(3, "Own Acme by Dec. 2: Here's How Many Shares You'd Need for $1,000 in Dividends"),
             item(4, "Acme Launches New Collection Marking 20 Years Of Partnership"),
             item(5, "EU opens antitrust probe into Acme")]
    got = [i.id for i in material_items(NewsBundle(ticker="ACME", company="Acme", items=items))]
    assert got == ["N1", "N5"]


def test_news_lines_cap_and_label_headline_matches() -> None:
    news = {f"T{i}": (NewsBundle(ticker=f"T{i}", company="x", items=[item(1, "Company recall announced")]), None)
            for i in range(9)}
    lines = news_lines(news)
    assert len(lines) == 4 and not lines[0].from_model


def _brief(alerts=(), still_open=()) -> Briefing:
    return Briefing(NOW, "Market: S&P 500 +0.8%", ["Portfolio 4,440 EUR, today +55 EUR (+1.3%)"], [], [],
                    list(alerts), still_open=list(still_open))


def test_quiet_day_says_no_action_needed() -> None:
    text = render_briefing(_brief())
    assert "No action needed." in text and "ALERT" not in text


def test_alert_day_never_says_no_action_needed_and_is_compact_without_a_model() -> None:
    alert = build_alert(None, event(), BUNDLE, PROFILE, InvestorProfile())
    text = render_briefing(_brief([alert]))
    assert "No action needed" not in text and "ALERT: Acme Corp (ACME)" in text
    assert "agent alerts --assess" in text and "1) What happened" not in text
    full = build_alert(ScriptedLLM(drop_assessment("market_or_sentiment", "hold")), event(), BUNDLE, PROFILE,
                       InvestorProfile())
    assert "1) What happened" in render_briefing(_brief([full]))


def test_alerts_are_not_repeated_until_worse_or_quiet_days_pass(tmp_path) -> None:
    store = Store(tmp_path / "a.db")
    e = event()
    fresh, seen = split_new(store, [e], NOW)
    assert fresh == [e] and seen == []
    record(store, fresh, NOW)
    fresh, seen = split_new(store, [e], NOW + timedelta(days=1))
    assert fresh == [] and seen[0][0] is e
    worse = event()
    worse.from_20d_high = (worse.from_20d_high or 0) - 0.08
    assert split_new(store, [worse], NOW + timedelta(days=1))[0] == [worse]
    assert split_new(store, [e], NOW + timedelta(days=6))[0] == [e]
    assert "Still below" in render_briefing(_brief(still_open=["ACME (reported 01 Dec)"]))
    assert "No action needed." in render_briefing(_brief(still_open=["ACME (reported 01 Dec)"]))


def test_thesis_review_flags_show_in_the_briefing_and_are_not_trades() -> None:
    from datetime import date

    from portfolio_agent.briefing import review_lines
    from portfolio_agent.config import AppConfig
    from portfolio_agent.reco import PositionFacts, assess_position

    f = PositionFacts(ticker="AAA", weight=0.1, pnl_vs_cost=None, price=10.0, price_as_of=date(2026, 12, 1),
                      price_stale=False, trend=None, rsi14=None, from_52w_high=-0.4)
    calm = PositionFacts(**{**f.__dict__, "ticker": "BBB", "from_52w_high": -0.05})
    recs = [assess_position(x, AppConfig(), NOW) for x in (f, calm)]
    lines = review_lines(recs)
    assert len(lines) == 1 and lines[0].startswith("AAA:")
    b = Briefing(generated_at=NOW, market="Market: x", portfolio=["Portfolio 1 EUR"], news=[], catalysts=[],
                 alerts=[], reviews=lines)
    text = render_briefing(b)
    assert "Thesis review:" in text and "not a trade" in text and "No action needed" not in text
