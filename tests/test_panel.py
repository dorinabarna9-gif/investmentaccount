"""The analyst panel: three agents brief from their own evidence, debate, and advise the final review."""

from datetime import UTC, date, datetime

import pandas as pd
from review_fixtures import DRAWDOWN, EVIDENCE, c, review

from portfolio_agent.assessment import SourcedValue
from portfolio_agent.llm.client import LLMError, LLMResult
from portfolio_agent.providers.base import PriceHistory
from portfolio_agent.reco.engine import PositionFacts
from portfolio_agent.reco.evidence import Evidence, market_context
from portfolio_agent.reco.panel import AGENTS, Brief, Rebuttal, Response, run_panel
from portfolio_agent.reco.review import build_prompt, policy_violations, run_review

NOW = datetime(2026, 12, 1, tzinfo=UTC)
PACK = [*EVIDENCE, Evidence("X1", "X", "fake:^GSPC", "2026-11-30", "Benchmark ^GSPC: 3-month -8.0%; 1-year +6.0%"),
        Evidence("M1", "M", "investor_profile.yaml", "2026-12-01", "Review horizon 1-3 years")]


def brief(leaning: str, *claims) -> Brief:
    return Brief(summary=claims[0], findings=list(claims[1:]), concerns=[], leaning=leaning, confidence="medium",
                 data_gaps=[])


class ByRole:
    """Answers per agent, picked from the system prompt; records what each agent was shown."""

    model = "fake-panel"

    def __init__(self, briefs: dict, rebuttals: dict | None = None, fail: set[str] = frozenset()):
        self.briefs, self.rebuttals, self.fail, self.seen = briefs, rebuttals or {}, fail, []

    def parse(self, system, user, schema):
        role = next(a.role for a in AGENTS if a.brief in system)
        self.seen.append((role, schema.__name__, user))
        if role in self.fail:
            raise LLMError("boom")
        out = self.briefs[role] if schema is Brief else self.rebuttals[role]
        return LLMResult(parsed=out, model=self.model, input_tokens=100, output_tokens=20)


BRIEFS = {
    "financial_health": brief("Buy more", c("Revenue compounded at 20.0% and P/S fell to 6.1", "D1", "D3"),
                              c("Operating margin is 31.0%", "D2"), c("Margin is 99.0%", "D2")),  # last one invented
    "news": brief("Hold", c("The only news is a sector-wide rotation, not company-specific", "N1")),
    "market_trends": brief("Hold", c("The stock is 30.0% below its high while the benchmark fell 8.0%", "P2", "X1")),
}
REBUTTALS = {
    "financial_health": Rebuttal(responses=[Response(to="market_trends", stance="agree",
                                                     point=c("The fall is wider than the market's", "P2", "X1"))],
                                 final_leaning="Buy more", confidence="medium", changed_mind=False, why="Cheap vs history"),
    "news": Rebuttal(responses=[Response(to="financial_health", stance="agree",
                                         point=c("Estimates rose from 3.10 to 3.40", "E1"))],
                     final_leaning="Buy more", confidence="medium", changed_mind=True, why="The numbers are strong"),
    "market_trends": Rebuttal(responses=[Response(to="news", stance="challenge",
                                                  point=c("Rotation can last; RSI is 12", "P3"))],  # RSI 12 invented
                              final_leaning="Hold", confidence="low", changed_mind=False, why="Timing is unclear"),
}


def test_each_agent_sees_only_its_own_evidence_in_the_brief() -> None:
    llm = ByRole(BRIEFS, REBUTTALS)
    run_panel(llm, "Holding: QUAL", PACK)
    shown = {role: user for role, kind, user in llm.seen if kind == "Brief"}
    assert 'id="D1"' in shown["financial_health"] and 'id="N1"' not in shown["financial_health"]
    assert 'id="N1"' in shown["news"] and 'id="D1"' not in shown["news"] and 'id="P1"' not in shown["news"]
    assert 'id="X1"' in shown["market_trends"] and 'id="D1"' not in shown["market_trends"]
    assert all('id="M1"' in u for u in shown.values())  # everyone sees the investor's mandate


def test_debate_shows_the_other_briefs_and_records_changed_minds() -> None:
    llm = ByRole(BRIEFS, REBUTTALS)
    p = run_panel(llm, "Holding: QUAL", PACK)
    debate = {role: user for role, kind, user in llm.seen if kind == "Rebuttal"}
    assert "Financial health analyst" in debate["news"] and "Market trends analyst" in debate["news"]
    assert p.calls == 6 and p.input_tokens == 600
    assert p.leanings == {"financial_health": "Buy more", "news": "Buy more", "market_trends": "Hold"}
    assert p.consensus is None and p.dissent("Buy more") == ["Market trends analyst: Hold (low)"]
    news = next(v for v in p.views if v.role == "news")
    assert news.rebuttal.changed_mind


def test_invented_numbers_are_dropped_from_the_panel() -> None:
    p = run_panel(ByRole(BRIEFS, REBUTTALS), "Holding: QUAL", PACK)
    fh = next(v for v in p.views if v.role == "financial_health")
    assert [x.text for x in fh.brief.findings] == ["Operating margin is 31.0%"]
    mt = next(v for v in p.views if v.role == "market_trends")
    assert mt.rebuttal.responses == [] and any("12" in d for d in mt.dropped_claims)


def test_a_failing_agent_is_reported_and_the_rest_still_debate() -> None:
    p = run_panel(ByRole(BRIEFS, REBUTTALS, fail={"news"}), "Holding: QUAL", PACK)
    news = next(v for v in p.views if v.role == "news")
    assert news.brief is None and news.error == "boom"
    assert p.calls == 4 and "no brief: boom" in p.transcript()


def test_panel_advises_but_the_policy_still_decides() -> None:
    # Even a unanimous panel cannot make the reviewer sell on price and market context alone.
    p = run_panel(ByRole({k: brief("Sell", c("Down 30.0% from the high", "P2")) for k in BRIEFS}), "Holding", PACK,
                  debate=False)
    assert p.consensus == "Sell"
    prompt = build_prompt(PositionFacts(ticker="QUAL", weight=None, pnl_vs_cost=None, price=70.0, price_as_of=None,
                                        price_stale=False, trend=None, rsi14=None, from_52w_high=-0.3),
                          PACK, DRAWDOWN, None, None, [], [], NOW, panel=p.transcript())
    assert "<analyst_panel>" in prompt and prompt.index("<analyst_panel>") < prompt.index("<evidence>")
    sell = review("Sell", "fundamental_or_governance", rationale=c("The market keeps falling", "P2", "X1"),
                  evidence_for=[c("Benchmark down 8.0%", "X1")])
    ev = {e.id: e for e in PACK}
    assert any("only by price evidence" in e for e in policy_violations(sell, ev, DRAWDOWN))

    class Twice:
        model = "fake"

        def parse(self, *a):
            return LLMResult(parsed=sell, model="fake", input_tokens=1, output_tokens=1)

    res = run_review(Twice(), prompt, PACK, DRAWDOWN)
    assert res.action == "Hold" and res.fell_back_to_hold


def test_market_context_compares_with_the_benchmark() -> None:
    idx = pd.date_range("2025-11-01", "2026-11-30", freq="B")
    def hist(sym: str, last: float) -> PriceHistory:
        close = [100.0] * (len(idx) - 70) + [last] * 70
        bars = pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": 1.0}, index=idx)
        return PriceHistory(sym, "USD", "fake", datetime(2026, 11, 30, tzinfo=UTC), bars)

    stock, bench = hist("QUAL", 70.0), hist("^GSPC", 92.0)
    f = PositionFacts(ticker="QUAL", weight=None, pnl_vs_cost=None, price=70.0, price_as_of=date(2026, 11, 30),
                      price_stale=False, trend=None, rsi14=None, from_52w_high=-0.3, sector="Technology")
    macro = [SourcedValue("VIX", "^VIX", 24.5, 0.1, datetime(2026, 11, 30), "fake")]
    items = market_context(f, stock, bench, macro)
    assert [e.id for e in items] == ["X1", "X2", "X3", "X4"] and all(e.kind == "X" for e in items)
    assert "QUAL return minus ^GSPC return" in items[1].text and "-22" in items[1].text
    assert "VIX: 24.50" in items[2].text and "Technology" in items[3].text


def test_review_holding_runs_the_panel_then_the_reviewer_and_stores_the_debate() -> None:
    from decimal import Decimal

    from fakes import FakeProvider, geometric, profile
    from review_fixtures import review as scripted_review

    from portfolio_agent.assessment import assess
    from portfolio_agent.cache.store import Store
    from portfolio_agent.config import AppConfig
    from portfolio_agent.models import Transaction, TxType
    from portfolio_agent.portfolio.ledger import build_portfolio
    from portfolio_agent.reco import assess_position, build_facts
    from portfolio_agent.reco.service import review_holding

    tx = Transaction(timestamp=datetime(2026, 1, 5, tzinfo=UTC), ticker="QUAL", type=TxType.BUY, raw_type="BUY - MARKET",
                     quantity=Decimal(10), price=Decimal(100), amount=Decimal(1000), currency="EUR", fx_rate=Decimal(1))
    pf = build_portfolio([tx], "EUR")
    fake = FakeProvider({"QUAL.DE": (geometric(100, -0.0015, 300), "EUR"), "^GSPC": (geometric(100, 0.0005, 300), "USD"),
                         "EURUSD=X": (geometric(1.1, 0, 300), "USD")},
                        {"QUAL.DE": profile("QUAL.DE", quote_type="EQUITY", sector="Technology", name="Qual AG")})
    cfg = AppConfig(symbols={"QUAL": "QUAL.DE"})
    a = assess(pf, cfg, fake, now=NOW, include_macro=False)
    rec = assess_position(build_facts(a, pf, cfg)[0], cfg, NOW)

    seen = {}

    class Panel:
        model = "fake-panel"

        def parse(self, system, user, schema):
            role = next(x.role for x in AGENTS if x.brief in system)
            seen.setdefault(role, user)
            out = brief("Hold", c("No company evidence beyond the price", "M1")) if schema is Brief else \
                Rebuttal(responses=[], final_leaning="Hold", confidence="low", changed_mind=False, why="Thin evidence")
            return LLMResult(parsed=out, model=self.model, input_tokens=10, output_tokens=1)

    class Reviewer:
        model = "fake-reviewer"
        prompt = ""

        def parse(self, system, user, schema):
            Reviewer.prompt = user
            hold = scripted_review("Hold", price_move=False, conditions=[], noise=[], valuation=[], evidence_for=[],
                                   risks=[], what_changed=c("Nothing material", "M1"),
                                   counter_argument=c("Evidence is thin", "M1"),
                                   action_rationale=c("Hold while evidence is thin", "M1"), view="unclear")
            return LLMResult(parsed=hold, model=self.model, input_tokens=100, output_tokens=10)

    rec2, res = review_holding(rec, a, cfg, fake, Store(":memory:"), Reviewer(), None, now=NOW, panel_llm=Panel())
    assert set(seen) == {"financial_health", "news", "market_trends"}
    assert 'kind="X"' in seen["market_trends"] and "^GSPC" in seen["market_trends"]
    assert "<analyst_panel>" in Reviewer.prompt
    assert rec2.action == "Hold" and res.input_tokens == 100 * res.attempts + 6 * 10
    panel = rec2.review["panel"]
    assert panel["consensus"] == "Hold" and panel["dissent"] == [] and panel["calls"] == 6
