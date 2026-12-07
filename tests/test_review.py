"""The thesis-review policy, with a scripted model. These encode the investor's principles:
a falling price, high RSI or crossed threshold is never enough for Trim/Sell; a broken thesis is."""

from datetime import UTC, datetime

from review_fixtures import BROKEN_EVIDENCE, DRAWDOWN, EVIDENCE, THESIS, c, review

from portfolio_agent.cache.store import Store
from portfolio_agent.llm.client import LLMResult
from portfolio_agent.reco import thesis as ts
from portfolio_agent.reco.engine import Flag, PositionFacts
from portfolio_agent.reco.review import Claim, build_prompt, check_claim, policy_violations, run_review

EV = {e.id: e for e in EVIDENCE}


class Scripted:
    model = "fake"

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def parse(self, system, user, schema):
        self.prompts.append(user)
        return LLMResult(parsed=self.answers.pop(0), model=self.model, input_tokens=10, output_tokens=5)


def test_quality_business_down_30pct_with_intact_thesis_is_not_sold() -> None:
    # The model tries Sell on the price fall, then again with a valuation excuse; both fail the policy.
    price_sell = review("Sell", "broken_thesis", status="intact",
                        rationale=c("The stock is down 30.0% and in a downtrend", "P1", "P3"), evidence_for=[])
    excuse = review("Sell", "extreme_valuation", view="opportunity",
                    rationale=c("The shares keep falling", "P1"), evidence_for=[])
    res = run_review(Scripted(price_sell, excuse), "prompt", EVIDENCE, DRAWDOWN)
    assert res.action == "Hold" and res.fell_back_to_hold and res.attempts == 2
    assert any("only by price evidence" in v for v in res.violations)


def test_quality_business_down_30pct_hold_or_buy_passes() -> None:
    assert run_review(Scripted(review("Hold")), "p", EVIDENCE, DRAWDOWN).action == "Hold"
    buy = review("Buy more", rationale=c("Intact thesis, rising estimates and a P/S of 6.1 vs 9.8 history", "E1", "D3"))
    res = run_review(Scripted(buy), "p", EVIDENCE, DRAWDOWN)
    assert res.action == "Buy more" and not res.violations


def test_drawdown_must_separate_stock_from_business() -> None:
    errs = policy_violations(review("Hold", price_move=False), EV, DRAWDOWN)
    assert any("the stock fell" in e for e in errs)


def test_broken_thesis_may_sell_for_the_thesis_reason() -> None:
    ev = {e.id: e for e in BROKEN_EVIDENCE}
    r = review("Sell", "broken_thesis", status="broken", view="unclear",
               rationale=c("Revenue fell from 14.40B to 10.00B and two years were restated", "D1", "N1"),
               evidence_for=[c("Latest quarter revenue fell 22.0%", "D2")],
               conditions=[], valuation=[], noise=[], risks=[],
               what_changed=c("Revenue is shrinking and the accounts were restated", "D1", "N1"),
               counter_argument=c("A restatement can clear the decks for a recovery", "N1"),
               price_move=None)
    assert policy_violations(r, ev, []) == []
    assert run_review(Scripted(r), "p", BROKEN_EVIDENCE, []).action == "Sell"


def test_high_rsi_and_strong_run_is_not_trimmed_on_that_basis() -> None:
    trim = review("Trim", "extreme_valuation", view="fair",
                  rationale=c("RSI of 27 and a sharp move call for taking profits", "P3"), evidence_for=[],
                  price_move=False)
    errs = policy_violations(trim, EV, [])
    assert any("only by price evidence" in e for e in errs)
    assert any("extreme_valuation but valuation_view" in e for e in errs)


def test_concentration_trim_needs_the_flag_and_intact_overweight_may_hold() -> None:
    overweight = [Flag("concentration", "review", "Position is above your 20% limit for a single stock")]
    hold = review("Hold", price_move=False)
    assert policy_violations(hold, EV, overweight) == []
    trim = review("Trim", "concentration", price_move=False, evidence_for=[c("Revenue CAGR 20.0%", "D1")])
    assert policy_violations(trim, EV, overweight) == []
    assert any("concentration is only valid" in e for e in policy_violations(trim, EV, []))


def test_mandate_exit_needs_a_mandate_flag() -> None:
    r = review("Sell", "mandate", price_move=False, evidence_for=[c("Revenue CAGR 20.0%", "D1")])
    assert any("not outside the mandate" in e for e in policy_violations(r, EV, []))
    mandate = [Flag("mandate", "review", "Outside your stated mandate")]
    assert policy_violations(r, EV, mandate) == []


def test_buy_more_cannot_rest_on_momentum() -> None:
    r = review("Buy more", rationale=c("Strong rebound off the low", "P1"), evidence_for=[c("RSI 27 is oversold", "P3")],
               price_move=False)
    assert any("not price behaviour" in e for e in policy_violations(r, EV, []))


def test_numbers_must_come_from_cited_evidence_with_rounding_allowed() -> None:
    assert check_claim(Claim(text="P/S of 6.1 vs 9.8 history", cites=["D3"]), EV, "x") == []
    assert check_claim(Claim(text="Revenue grew about 20% a year to 14.4B", cites=["D1"]), EV, "x") == []
    assert check_claim(Claim(text="Revenue grew 35% last year", cites=["D1"]), EV, "x") != []
    assert check_claim(Claim(text="Margins of 31.0%", cites=["D9"]), EV, "x") != []
    assert check_claim(Claim(text="No citation", cites=[]), EV, "x") != []


def test_prompt_keeps_cost_basis_and_amounts_out() -> None:
    f = PositionFacts(ticker="QUAL", name="Quality Co", weight=0.3127, pnl_vs_cost=-0.4321, price=70.0)
    p = build_prompt(f, EVIDENCE, DRAWDOWN, None, None, [], [], datetime(2026, 12, 1, tzinfo=UTC))
    assert "43.2" not in p and "31.3" not in p and "0.31" not in p and "Draft one" in p


def test_thesis_versions_and_confirmation() -> None:
    store = Store(":memory:")
    assert ts.current(store, "qual") is None
    v1 = ts.save(store, "qual", THESIS, "drafted")
    assert (v1.version, v1.status) == (1, "draft_unconfirmed")
    v2 = ts.confirm(store, "QUAL")
    assert (v2.version, v2.status, v2.author) == (2, "confirmed", "you")
    assert [v.version for v in ts.history(store, "QUAL")] == [1, 2]
