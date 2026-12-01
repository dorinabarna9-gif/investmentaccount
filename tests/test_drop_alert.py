"""Sharp-drop alerts: detection from profile thresholds, and guardrails so a fall alone never says sell."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from portfolio_agent.alerts import build_alert, detect_drops, render_alert_text
from portfolio_agent.alerts.drop import DropAssessment, valuation_facts
from portfolio_agent.llm.client import LLMError, LLMResult
from portfolio_agent.llm.summarize import NewsPoint
from portfolio_agent.news.models import NewsBundle, NewsItem
from portfolio_agent.profile import InvestorProfile, Limits
from portfolio_agent.providers.base import PriceHistory, Profile

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def history(closes: list[float], volume: float = 1e6) -> PriceHistory:
    idx = pd.bdate_range(end="2026-11-30", periods=len(closes))
    c = pd.Series(closes, index=idx)
    bars = pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": volume}, index=idx)
    bars.iloc[-1, bars.columns.get_loc("volume")] = volume * 3
    return PriceHistory("X", "USD", "fake", NOW, bars)


def item(i: int, headline: str, summary: str = "") -> NewsItem:
    return NewsItem(id=f"N{i}", ticker="ACME", headline=headline, summary=summary, source="Wire", provider="t",
                    url=f"https://x.com/{i}", published_at=NOW - timedelta(hours=i), fetched_at=NOW)


BUNDLE = NewsBundle(ticker="ACME", company="Acme Corp", items=[
    item(1, "Acme cuts full-year guidance", "Management lowered revenue guidance by 12% citing a lost customer."),
    item(2, "Chip stocks slide as yields rise", "Broad sell-off in semiconductors on Monday.")])
PROFILE = Profile("ACME", "fake", NOW, name="Acme Corp", fundamentals={"pe_forward": 28.4, "pe_trailing": 41.0})


class ScriptedLLM:
    model = "fake"

    def __init__(self, *answers: DropAssessment | Exception):
        self.answers = list(answers)
        self.calls = 0

    def parse(self, system, user, schema):
        self.calls += 1
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return LLMResult(parsed=a, model=self.model)


def assessment(cause: str, leaning: str, confidence: str = "medium", text: str = "Guidance was cut.",
               cites: list[str] | None = None, reasoning: str = "Because.") -> DropAssessment:
    return DropAssessment(what_happened=[NewsPoint(text=text, cites=cites if cites is not None else ["N1"])],
                          cause=cause, cause_reasoning="See news.", leaning=leaning, confidence=confidence,
                          reasoning=reasoning)


def event(**kw):
    base = [100.0] * 40 + [99, 98, 97, 96, 95, 86]
    return detect_drops({"ACME": history(base)}, Limits(**kw))[0]


def test_detect_uses_profile_thresholds() -> None:
    calm = history([100.0] * 40 + [99.0])
    assert detect_drops({"A": calm}, Limits()) == []
    e = detect_drops({"ACME": history([100.0] * 40 + [100, 100, 100, 100, 100, 90])}, Limits())[0]
    assert e.move_1d == pytest.approx(-0.10) and any("1-day" in t for t in e.triggers)
    assert e.volume_ratio == 3.0
    # a looser profile threshold turns the same drop into no alert
    assert detect_drops({"ACME": history([100.0] * 40 + [100, 100, 100, 100, 100, 90])},
                        Limits(drop_1d=-0.2, drop_5d=-0.2, drop_from_20d_high=-0.2)) == []


def test_valuation_comes_from_fetched_fundamentals_only() -> None:
    assert valuation_facts(PROFILE) == ["Forward P/E 28.4", "Trailing P/E 41.0"]
    assert valuation_facts(None) == []


def test_no_model_means_facts_and_hold() -> None:
    a = build_alert(None, event(), BUNDLE, PROFILE, InvestorProfile())
    assert (a.leaning, a.confidence, a.assessment) == ("hold", "low", None)
    text = render_alert_text(a)
    assert "Forward P/E 28.4" in text and "leaning" in text and "Not assessed" in text
    assert "A fall alone is not a reason to sell" in text


def test_no_news_means_hold_low_and_the_model_is_not_called() -> None:
    llm = ScriptedLLM()
    a = build_alert(llm, event(), NewsBundle(ticker="ACME", company="Acme", items=[]), PROFILE, InvestorProfile())
    assert llm.calls == 0 and (a.leaning, a.confidence) == ("hold", "low")
    assert "not a reason to act" in " ".join(a.notes)


def test_trim_needs_a_business_change_add_needs_intact_thesis() -> None:
    sentiment_trim = build_alert(ScriptedLLM(assessment("market_or_sentiment", "trim", "high")), event(), BUNDLE,
                                 PROFILE, InvestorProfile())
    assert sentiment_trim.leaning == "hold" and "reduced to hold" in " ".join(sentiment_trim.notes)
    real_trim = build_alert(ScriptedLLM(assessment("thesis_or_business_change", "trim", "high")), event(), BUNDLE,
                            PROFILE, InvestorProfile())
    assert (real_trim.leaning, real_trim.confidence) == ("trim", "high")
    bad_add = build_alert(ScriptedLLM(assessment("thesis_or_business_change", "add")), event(), BUNDLE, PROFILE,
                          InvestorProfile())
    assert bad_add.leaning == "hold"
    good_add = build_alert(ScriptedLLM(assessment("market_or_sentiment", "add", text="Chips slid on Monday.",
                                                  cites=["N2"])), event(), BUNDLE, PROFILE, InvestorProfile())
    assert good_add.leaning == "add"
    unclear = build_alert(ScriptedLLM(assessment("unclear", "add", "high")), event(), BUNDLE, PROFILE, InvestorProfile())
    assert (unclear.leaning, unclear.confidence) == ("hold", "low")


def test_invented_numbers_are_retried_then_rejected() -> None:
    bad = assessment("thesis_or_business_change", "trim", text="Guidance cut by 40%.")
    llm = ScriptedLLM(bad, bad)
    a = build_alert(llm, event(), BUNDLE, PROFILE, InvestorProfile())
    assert llm.calls == 2 and a.assessment is None and a.leaning == "hold"
    assert "rejected" in " ".join(a.notes)
    fixed = ScriptedLLM(bad, assessment("thesis_or_business_change", "trim", text="Guidance cut by 12%."))
    assert build_alert(fixed, event(), BUNDLE, PROFILE, InvestorProfile()).leaning == "trim"
    # numbers in the free-text reasoning are checked against the evidence too
    sneaky = assessment("thesis_or_business_change", "trim", reasoning="Fair value is 55 per share.")
    assert build_alert(ScriptedLLM(sneaky, sneaky), event(), BUNDLE, PROFILE, InvestorProfile()).assessment is None


def test_model_failure_degrades_to_facts() -> None:
    a = build_alert(ScriptedLLM(LLMError("rate limited")), event(), BUNDLE, PROFILE, InvestorProfile())
    assert a.leaning == "hold" and "rate limited" in " ".join(a.notes)


def test_alert_text_covers_the_four_parts_and_never_offers_sell() -> None:
    a = build_alert(ScriptedLLM(assessment("thesis_or_business_change", "trim", "medium", reasoning="Lost customer.")),
                    event(), BUNDLE, PROFILE, InvestorProfile())
    text = render_alert_text(a)
    for part in ("1) What happened", "2) Business or sentiment?", "3) Valuation now", "4) Your options (you decide)"):
        assert part in text
    assert "Guidance was cut. [N1]" in text and "<- leaning" in text
    assert "sell" not in text.replace("reason to sell", "").lower()
