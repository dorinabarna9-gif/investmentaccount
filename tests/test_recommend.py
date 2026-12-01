"""Phase 4: risk rules, constraint enforcement on the model, validation, and the recommendations log."""

from datetime import UTC, datetime, timedelta

from portfolio_agent.cache import Store
from portfolio_agent.config import InvestorProfile, LLMOptions, RiskRules
from portfolio_agent.llm.client import LLMResult
from portfolio_agent.news.models import NewsItem
from portfolio_agent.recommend import PositionFacts, evaluate_rules, recommend_position
from portfolio_agent.recommend.engine import Point, Verdict
from portfolio_agent.recommend.rules import allowed_actions, baseline_action

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def facts(**kw) -> PositionFacts:
    base = dict(ticker="NVDA", name="NVIDIA", symbol="NVDA", is_etf=False, sector="Technology", currency="USD",
                weight=0.10, sector_weight=0.30, currency_weight=0.50, price=100.0, price_as_of=NOW, price_stale=False,
                pnl_vs_cost_pct=0.05, pnl_base=500.0, value_base=5000.0, quantity=10.0, tech=None,
                drawdown_20d_high=-0.02, next_earnings_days=None, next_earnings=None)
    base.update(kw)
    return PositionFacts(**base)  # type: ignore[arg-type]


RULES, PROFILE = RiskRules(), InvestorProfile()


def codes(f: PositionFacts) -> set[str]:
    return {x.code for x in evaluate_rules(f, RULES, PROFILE)}


def test_quiet_position_has_no_flags_and_all_actions() -> None:
    fl = evaluate_rules(facts(), RULES, PROFILE)
    assert fl == [] and baseline_action(fl) == "Hold" and "Buy more" in allowed_actions(fl)


def test_over_cap_forces_trim_and_forbids_buy() -> None:
    fl = evaluate_rules(facts(weight=0.30), RULES, PROFILE)
    assert baseline_action(fl) == "Trim"
    assert allowed_actions(fl) == ["Sell", "Trim"]
    # (0.30 - 0.20) / (0.30 * 0.80) = 41.7% of the position
    assert "41.7%" in fl[0].text


def test_etf_uncapped_by_default_but_capped_when_set() -> None:
    assert "over_position_cap" not in codes(facts(is_etf=True, weight=0.60))
    capped = evaluate_rules(facts(is_etf=True, weight=0.60), RiskRules(max_etf_weight=0.5), PROFILE)
    assert capped and capped[0].code == "over_position_cap"


def test_stop_loss_baseline_is_sell_and_review_level_is_not() -> None:
    assert baseline_action(evaluate_rules(facts(pnl_vs_cost_pct=-0.25), RULES, PROFILE)) == "Sell"
    mild = evaluate_rules(facts(pnl_vs_cost_pct=-0.12), RULES, PROFILE)
    assert [x.code for x in mild] == ["review_cost_drawdown"] and baseline_action(mild) == "Hold"


def test_sector_excluded_earnings_and_stale_price() -> None:
    assert "sector_cap" in codes(facts(sector_weight=0.60))
    assert "excluded" in evaluate_rules(facts(), RULES, InvestorProfile(excluded_tickers=["NVDA"])).__iter__().__next__().code
    assert "earnings_soon" in codes(facts(next_earnings_days=3, next_earnings="2026-12-04"))
    assert "earnings_soon" not in codes(facts(next_earnings_days=30, next_earnings="2027-01-01"))
    assert "data_quality" in codes(facts(price_stale=True))


class ScriptedLLM:
    model = "fake"

    def __init__(self, *answers: Verdict):
        self.answers, self.prompts = list(answers), []

    def parse(self, system, user, schema):
        self.prompts.append(user)
        return LLMResult(parsed=self.answers.pop(0), model="fake", input_tokens=10, output_tokens=5)


def verdict(action="Hold", pts=None) -> Verdict:
    return Verdict(action=action, confidence="medium", rationale=pts or [Point(text="Weight is 10.0% of the portfolio.", cites=["F2"])],
                   risks=[], would_change_if="New guidance.")


def run(f, llm, news=()):
    return recommend_position(f, evaluate_rules(f, RULES, PROFILE), list(news), PROFILE, llm, LLMOptions(), now=NOW)


def test_rules_only_without_model() -> None:
    r = run(facts(weight=0.30), None)
    assert (r.action, r.source, r.confidence) == ("Trim", "rules", "rules-only") and r.rationale


def test_model_valid_answer_is_used() -> None:
    r = run(facts(), ScriptedLLM(verdict()))
    assert r.source == "model" and r.action == "Hold" and r.rationale[0].cites == ["F2"]


def test_model_cannot_buy_when_rules_forbid() -> None:
    r = run(facts(weight=0.30), ScriptedLLM(verdict("Buy more", [Point(text="Weight is 30.0% of the portfolio.", cites=["F2"])])))
    assert r.action == "Trim" and r.confidence == "low" and any("do not allow" in n for n in r.notes)


def test_invented_number_retries_then_drops_to_rules() -> None:
    bad = verdict(pts=[Point(text="Weight is 44.0% of the portfolio.", cites=["F2"])])
    llm = ScriptedLLM(bad, bad)
    r = run(facts(), llm)
    assert len(llm.prompts) == 2 and "'44.0'" not in llm.prompts[0] and "44" in llm.prompts[1]
    assert r.source == "rules" and any("Rejected" in n for n in r.notes)
    assert r.input_tokens == 20


def test_news_items_are_citable_evidence() -> None:
    n = NewsItem(id="N1", ticker="NVDA", headline="NVIDIA lifts buyback by $60 billion", source="Wire", provider="t",
                 url="u", published_at=NOW - timedelta(hours=2), fetched_at=NOW)
    pt = Point(text="Board added $60 billion to the buyback.", cites=["N1"])
    r = run(facts(), ScriptedLLM(verdict(pts=[pt])), [n])
    assert r.source == "model" and r.rationale[0].cites == ["N1"]


def test_stale_data_gives_no_call_without_model_call() -> None:
    llm = ScriptedLLM()
    r = run(facts(price_stale=True), llm)
    assert r.action == "No call" and llm.prompts == []


def test_sizes_stay_out_of_prompt_unless_allowed() -> None:
    llm = ScriptedLLM(verdict())
    run(facts(), llm)
    assert "5,000" not in llm.prompts[0] and "10.0" in llm.prompts[0]
    llm2 = ScriptedLLM(verdict())
    recommend_position(facts(), [], [], PROFILE, llm2, LLMOptions(share_position_sizes=True), now=NOW)
    assert "5,000 EUR" in llm2.prompts[0]


def test_log_roundtrip() -> None:
    s = Store(":memory:")
    r = run(facts(), None)
    s.log_recommendation(r.generated_at, r.ticker, r.action, r.confidence, r.source, r.model, r.baseline, r.price,
                         r.price_as_of, r.weight, r.model_dump_json())
    rows = s.recommendations("NVDA")
    assert len(rows) == 1 and rows[0]["action"] == "Hold" and rows[0]["price"] == 100.0
    assert s.recommendations("AAPL") == []
