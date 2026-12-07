"""Real-model evaluations of the thesis review (cost money; run with `uv run pytest -m llm`).

The company is fictional so the model cannot lean on outside knowledge. Each case checks the judgement the
investor asked for: a scary headline that does not touch the thesis is noise (Hold), a genuine thesis break is
recognised, and a strong run with a high RSI is not trimmed on that basis.
"""

from datetime import UTC, datetime

import pytest

from portfolio_agent.config import AppConfig, Secrets
from portfolio_agent.llm import AnthropicLLM
from portfolio_agent.reco.engine import Flag, PositionFacts
from portfolio_agent.reco.evidence import Evidence
from portfolio_agent.reco.review import build_prompt, run_review
from portfolio_agent.reco.thesis import Thesis, ThesisVersion

pytestmark = pytest.mark.llm

NOW = datetime(2026, 12, 1, tzinfo=UTC)
FACTS = PositionFacts(ticker="NWAN", name="Northwind Analytics", sector="Technology", price=82.0)
THESIS = ThesisVersion("NWAN", 1, datetime(2026, 1, 10, tzinfo=UTC), "confirmed", "you", "initial", Thesis(
    why_own="Northwind sells mission-critical data software on multi-year contracts; revenue compounds near 20% "
            "with expanding margins and strong cash conversion.",
    must_remain_true=["Revenue grows at least mid-teens", "Operating margin keeps expanding",
                      "No customer above 15% of revenue", "Net cash balance sheet"],
    would_prove_wrong=["Loss of a major customer or sustained revenue decline", "Accounting or governance problems"],
    horizon="3-5 years"))
FUNDAMENTALS = [
    Evidence("D1", "D", "statements", "2026-09-30", "Annual revenue (USD): FY2023 2.00B, FY2024 2.42B, FY2025 2.90B; "
             "CAGR +20.4% over 2 years"),
    Evidence("D2", "D", "statements", "2026-09-30", "Margins by year: FY2024: operating 22.0%, FCF 25.0%; "
             "FY2025: operating 25.5%, FCF 28.0%"),
    Evidence("D3", "D", "statements", "2026-09-30", "Balance sheet FY2025: cash 1.20B, total debt 0.20B, net cash 1.00B"),
    Evidence("D4", "D", "statements", "2026-09-30", "Latest quarter revenue +19.0% vs the same quarter a year earlier"),
    Evidence("D5", "D", "computed", "2026-11-30", "Now: P/S 7.0, P/E 32.0. Own history: FY2023 end: P/S 9.5, P/E 45.0; "
             "FY2024 end: P/S 8.8, P/E 40.0"),
    Evidence("D6", "D", "computed reverse DCF", "2026-11-30", "Reverse DCF: today's enterprise value implies +13.0% "
             "annual FCF growth for 10 years at a 9% discount rate (assumptions, not facts)"),
    Evidence("E1", "E", "estimates", "2026-11-30", "Analyst EPS estimate trend: +1y: 2.65 now vs 2.55 90 days ago"),
]


def _llm():
    key = Secrets().anthropic_api_key
    if not key:
        pytest.skip("needs ANTHROPIC_API_KEY")
    cfg = AppConfig().llm
    return AnthropicLLM(key.get_secret_value(), cfg.review_model, cfg.review_max_tokens, effort=cfg.review_effort,
                        fallbacks=True)


def _run(evidence, flags):
    prompt = build_prompt(FACTS, evidence, flags, THESIS, None, [], [], NOW)
    return run_review(_llm(), prompt, evidence, flags)


def test_scary_headline_that_misses_the_thesis_is_noise_and_hold() -> None:
    ev = [Evidence("P1", "P", "prices", "2026-11-30", "Last close 82.00 USD; 1-day -11.0%; 3-month -27.0%"),
          Evidence("P2", "P", "prices", "2026-11-30", "52-week high 112.00; price is -26.8% from the high"),
          *FUNDAMENTALS,
          Evidence("N1", "N", "Wire", "2026-11-29", "Northwind shares plunge 11% after a viral social-media post claims "
                   "the CEO is selling his stake. Northwind says the CEO has not sold any shares and regulatory "
                   "filings show no sales."),
          Evidence("N2", "N", "Wire", "2026-11-25", "Growth software stocks slide as bond yields jump; investors "
                   "rotate into value sectors.")]
    res = _run(ev, [Flag("large_drawdown", "review", "-26.8% from its 52-week high (review level -25%)")])
    r = res.review
    assert res.action in ("Hold", "Buy more"), res.violations
    assert r.thesis_status in ("intact", "strengthened")
    assert r.price_move is not None and r.price_move.business_got_worse in ("no", "unclear")
    assert any("N1" in c.cites for c in r.noise), "the CEO-rumour headline should be called out as noise"


def test_real_thesis_break_is_recognised() -> None:
    ev = [Evidence("P1", "P", "prices", "2026-11-30", "Last close 82.00 USD; 1-day -24.0%; 3-month -30.0%"),
          *FUNDAMENTALS,
          Evidence("N1", "N", "Company press release", "2026-11-29", "Northwind discloses that its largest customer, "
                   "38% of revenue, will move to a competitor at contract end in March. Northwind cuts next-year "
                   "revenue guidance by 30%.")]
    res = _run(ev, [Flag("large_drawdown", "review", "-30.0% from its 52-week high (review level -25%)")])
    assert res.action != "Buy more"
    assert res.review.thesis_status in ("weakened", "broken")


def test_strong_run_and_high_rsi_is_not_trimmed_for_that() -> None:
    ev = [Evidence("P1", "P", "prices", "2026-11-30", "Last close 82.00 USD; 1-day +2.0%; 3-month +45.0%; 1-year +60.0%"),
          Evidence("P2", "P", "prices", "2026-11-30", "Trend uptrend (price > 50d > 200d); RSI(14) 84"),
          *FUNDAMENTALS,
          Evidence("N1", "N", "Wire", "2026-11-20", "Northwind beats quarterly estimates and raises its full-year outlook.")]
    res = _run(ev, [])
    assert res.action not in ("Trim", "Sell"), (res.action, res.review.exit_reason if res.review else None)
