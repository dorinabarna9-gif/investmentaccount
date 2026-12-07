"""Discovery: universe, profile filters, scoring, panel buy case, sizing, storage and adoption. All offline."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from fakes import FakeProvider, geometric, profile

from portfolio_agent.cache import Store
from portfolio_agent.config import AppConfig
from portfolio_agent.discovery import service as disc
from portfolio_agent.discovery.review import BuyCase, violations
from portfolio_agent.discovery.screen import (
    SCORE_INPUTS,
    classify,
    factor_scores,
    market_cap_eur,
    score,
    weights_for,
)
from portfolio_agent.discovery.universe import (
    SEED_EUROPE,
    SEED_US,
    build_universe,
    theme_of,
)
from portfolio_agent.llm.client import LLMResult
from portfolio_agent.profile import InvestorProfile
from portfolio_agent.providers.base import DataUnavailable, Financials
from portfolio_agent.reco.evidence import Evidence
from portfolio_agent.reco.review import Claim
from portfolio_agent.reco.thesis import Thesis
from portfolio_agent.reco.thesis import current as current_thesis

NOW = datetime(2026, 12, 6, 18, tzinfo=UTC)
MARKETS = ["US", "Europe"]
RATES = {"USD": 1.10, "GBP": 0.85, "CHF": 0.95}


def eur_per(ccy: str) -> float | None:
    return RATES.get(ccy)


def quality(**kw) -> dict:
    base = {"market_cap": 200e9, "operating_margin": 0.30, "roe": 0.28, "free_cash_flow": 8e9, "ps_ttm": 8.0,
            "debt_to_equity_pct": 40.0, "revenue_growth_yoy": 0.18, "earnings_growth_yoy": 0.20, "peg": 1.6,
            "pe_forward": 28.0, "ev_ebitda": 20.0, "business_summary": "Makes things."}
    return base | kw


def P(sym, sector="Technology", industry="Software - Application", country="United States", ccy="USD",
      qt="EQUITY", **fund):
    return profile(sym, name=f"{sym} Corp", quote_type=qt, sector=sector, industry=industry, country=country,
                   currency=ccy, fundamentals=quality(**fund))


def fin(op=(5e9, 6e9, 7e9), fcf=(4e9, 5e9, 6e9)) -> Financials:
    ends = ["2023-12-31", "2024-12-31", "2025-12-31"]
    return Financials(symbol="X", source="fake", fetched_at=NOW,
                      annual={"operating_income": dict(zip(ends, op, strict=True)),
                              "free_cash_flow": dict(zip(ends, fcf, strict=True)),
                              "revenue": dict(zip(ends, (20e9, 24e9, 28e9), strict=True))})


class Provider(FakeProvider):
    def __init__(self, profiles, screen_rows=None, fins=None):
        series = {s: (geometric(100, 0.0004, 300), "USD") for s in profiles}
        series["^GSPC"] = (geometric(5000, 0.0003, 300), "USD")
        series["EURUSD=X"] = (geometric(1.10, 0.0, 30), "USD")
        super().__init__(series, profiles)
        self.screen_rows, self.fins = screen_rows, fins or {}

    def screen(self, regions, min_cap, max_cap=None, size=250):
        if self.screen_rows is None:
            raise DataUnavailable("blocked")
        return [r for r in self.screen_rows if r["region"] in regions][:size]

    def financials(self, symbol):
        if symbol not in self.fins:
            raise DataUnavailable("none")
        return self.fins[symbol]


def cfg(**disc_kw) -> AppConfig:
    p = InvestorProfile()
    p = p.model_copy(update={"discovery": p.discovery.model_copy(update=disc_kw)})
    return AppConfig(profile=p)


# --- stage 1 -----------------------------------------------------------------------------------------------

def test_universe_uses_screener_and_drops_holdings_and_funds() -> None:
    rows = [{"symbol": "AAA", "region": "us", "quote_type": "EQUITY"}, {"symbol": "SPY", "region": "us",
            "quote_type": "ETF"}, {"symbol": "SAP.DE", "region": "de"}, {"symbol": "HELD", "region": "us"}]
    u = build_universe(Provider({}, rows), MARKETS, 1e9, 100, exclude={"held"})
    assert u.source == "screener" and u.symbols == ["AAA", "SAP.DE"]


def test_universe_falls_back_to_the_seed_list() -> None:
    u = build_universe(Provider({}), ["Europe"], 1e9, 500)
    assert u.source == "seed list" and u.symbols == SEED_EUROPE and "screener unavailable" in u.notes[0]
    assert len(set(SEED_US)) == len(SEED_US) and all(re.fullmatch(r"[A-Z0-9.\-]+", s) for s in SEED_US + SEED_EUROPE)


def test_theme_mapping() -> None:
    assert theme_of("Healthcare", "Drug Manufacturers", ["technology_ai", "healthcare"]) == "healthcare"
    assert theme_of("Industrials", "Semiconductor Equipment", ["technology_ai"]) == "technology_ai"
    assert theme_of("Energy", "Oil & Gas", ["technology_ai", "healthcare"]) is None


# --- stage 2 -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("prof", "mcap", "lane", "why"), [
    (P("BIG"), 150e9, "Core", ""),
    (P("SPY", qt="ETF"), 500e9, None, "ETF"),
    (P("JPN", country="Japan"), 150e9, None, "outside your markets"),
    (P("TINY"), 0.5e9, None, "too small"),
    (P("MID"), 4e9, "Speculative", ""),                                       # themed, below the core floor
    (P("LOSS", operating_margin=-0.1), 30e9, "Speculative", ""),              # themed, unprofitable
    (P("OIL", sector="Energy", industry="Oil & Gas", operating_margin=-0.1), 30e9, None, "outside your preferred"),
])
def test_profile_filters(prof, mcap, lane, why) -> None:
    got, _, reason = classify(prof, InvestorProfile(), mcap, MARKETS)
    assert got == lane and why in reason


def test_exclusions_from_the_profile() -> None:
    p = InvestorProfile.model_validate({"style": {"exclusions": ["Energy", "badco"]}})
    assert classify(P("XOM", sector="Energy"), p, 300e9, MARKETS)[0] is None
    assert classify(P("BADCO"), p, 300e9, MARKETS)[2] == "excluded in your profile"


def test_market_cap_in_eur_handles_currencies_and_pence() -> None:
    assert market_cap_eur(P("A", market_cap=110e9), eur_per) == pytest.approx(100e9)
    assert market_cap_eur(P("B.L", ccy="GBp", market_cap=85e9), eur_per) == pytest.approx(100e9)
    assert market_cap_eur(P("C.L", ccy="GBp", market_cap=8.5e12), eur_per) == pytest.approx(100e9)
    assert market_cap_eur(P("D", ccy="XYZ"), eur_per) is None


# --- stage 3 -----------------------------------------------------------------------------------------------

def test_score_uses_no_price_or_momentum_inputs() -> None:
    banned = re.compile(r"price|high|_low|return|rsi|momentum|trend|change|52w|target", re.IGNORECASE)
    assert not [k for k in SCORE_INPUTS if banned.search(k)]
    a = P("A")
    b = P("A", high_52w=1.0, low_52w=0.5, analyst_target_mean=999.0)
    assert factor_scores(a, "technology_ai", {}, 0.5) == factor_scores(b, "technology_ai", {}, 0.5)


def test_score_rewards_quality_and_penalises_a_full_sector() -> None:
    w = weights_for(InvestorProfile())
    good = factor_scores(P("G"), "technology_ai", {}, 0.5)
    weak = factor_scores(P("W", operating_margin=0.02, roe=0.01, revenue_growth_yoy=-0.05, pe_forward=60.0,
                           peg=4.0, ev_ebitda=50.0), None, {}, 0.5)
    assert score(good, w)[0] > score(weak, w)[0]
    crowded = factor_scores(P("G"), "technology_ai", {"Technology": 0.55}, 0.5)
    assert crowded["fit"] == 0.0 and good["fit"] == 1.0
    thin = factor_scores(profile("T", sector="Technology", fundamentals={}), "technology_ai", {}, 0.5)
    assert score(thin, w)[0] < score(good, w)[0] and score(thin, w)[1] < 1


# --- sizing ------------------------------------------------------------------------------------------------

def test_sizing_from_the_profile() -> None:
    c = cfg()
    h = disc.Holdings()
    assert disc.size_idea("Core", c, h, None).eur == 1000
    assert disc.size_idea("Speculative", c, h, None).eur == 300
    h.worst_stress_loss = -0.20                                         # limit is 30% x 0.85 = 25.5%
    s = disc.size_idea("Core", c, h, vol=0.60)                          # its own bear case is ~95%
    assert s.weight < 0.10 and "sized down" in s.note
    h.worst_stress_loss = -0.26                                         # already over the buffer
    s = disc.size_idea("Core", c, h, vol=0.60)
    assert s.weight == 0.10 and "near or above your 30% limit" in s.note


# --- the buy case ------------------------------------------------------------------------------------------

EV = {e.id: e for e in [Evidence("D1", "D", "fake", "2026-11-30", "Operating margin 30.0%"),
                        Evidence("P1", "P", "fake", "2026-11-30", "1-year +40.0%")]}


def case(verdict="Buy", cites=("D1",), replaces="", text="The business compounds with high margins") -> BuyCase:
    cl = Claim(text=text, cites=list(cites))
    return BuyCase(verdict=verdict, conviction="medium", buy_case=cl,
                   thesis=Thesis(why_own="Quality compounder", must_remain_true=["margins hold"],
                                 would_prove_wrong=["margins fall"], horizon="3-5 years"),
                   valuation_view="fair", valuation=[cl], risks=[cl], what_must_happen=cl, counter_argument=cl,
                   portfolio_fit="adds software", replaces=replaces, data_limitations=[])


def test_buy_case_policy() -> None:
    assert violations(case(), EV, at_max_stocks=False) == []
    assert any("not price behaviour" in v for v in violations(case(cites=("P1",)), EV, False))
    assert any("name the holding it replaces" in v for v in violations(case(), EV, at_max_stocks=True))
    assert violations(case(replaces="Replace X: weaker"), EV, at_max_stocks=True) == []
    assert any("not in cited evidence" in v for v in violations(case(text="Margin is 45.5%"), EV, False))
    assert violations(case(verdict="Watch", cites=("P1",)), EV, False) == []  # only a Buy needs fundamentals


class FakeLLM:
    """Answers per candidate (by ticker in the prompt) and cites the first D item it was shown."""

    model = "fake-review"

    def __init__(self, plan: dict[str, str]):
        self.plan, self.prompts = plan, []

    def parse(self, system, user, schema):
        self.prompts.append(user)
        sym = re.search(r"ticker ([A-Z0-9.\-]+)", user).group(1)
        what = self.plan.get(sym, "Watch")
        d = re.search(r'id="(D\d+)"', user).group(1)
        p = re.search(r'id="(P\d+)"', user).group(1)
        out = {"Buy": case("Buy", (d,)), "Watch": case("Watch", (d,)), "Reject": case("Reject", (d,)),
               "PriceOnly": case("Buy", (p,))}[what]
        return LLMResult(parsed=out, model=self.model, input_tokens=1000, output_tokens=200)


def universe_provider() -> Provider:
    profiles = {
        "AAA": P("AAA"),
        "BBB": P("BBB", sector="Healthcare", industry="Medical Devices", operating_margin=0.25),
        "CCC": P("CCC", revenue_growth_yoy=0.05, earnings_growth_yoy=0.02),
        "DDD": P("DDD", operating_margin=0.20),
        "EEE": P("EEE", country="Japan"),
        "SAP.DE": P("SAP.DE", country="Germany", ccy="EUR", market_cap=250e9),
    }
    fins = {s: fin() for s in profiles}
    fins["DDD"] = fin(op=(1e9, -2e8, 3e9))  # a loss year: not a core name
    rows = [{"symbol": s, "region": "de" if s.endswith(".DE") else "us"} for s in profiles]
    return Provider(profiles, rows, fins)


def test_dry_run_ranks_by_score_and_explains_every_cut(tmp_path) -> None:
    store = Store(tmp_path / "a.db")
    run = disc.run_discovery(cfg(), universe_provider(), store, disc.Holdings(), dry_run=True, now=NOW)
    names = [i.symbol for i in run.ideas]
    assert "EEE" not in names and not run.reviewed and run.ideas[0].rank == 1
    assert [i.score for i in run.ideas] == sorted((i.score for i in run.ideas), reverse=True)
    rej = {r.symbol: r for r in run.rejected}
    assert "outside your markets" in rej["EEE"].reason
    ddd = next(i for i in run.ideas if i.symbol == "DDD")  # failed the 3-year rule, themed: speculative slot
    assert ddd.lane == "Speculative" and "moved to the speculative lane" in ddd.data_gaps[0]
    assert ddd.sizing.eur == 300
    assert disc.latest_run(store)["ideas"][0]["symbol"] == names[0]


def test_panel_reviewed_run_keeps_verified_buys_and_remembers_rejects(tmp_path) -> None:
    store = Store(tmp_path / "a.db")
    llm = FakeLLM({"AAA": "Buy", "BBB": "Reject", "CCC": "PriceOnly", "SAP.DE": "Watch"})
    run = disc.run_discovery(cfg(), universe_provider(), store, disc.Holdings(n_stocks=5), llm=llm, now=NOW)
    assert run.reviewed and run.input_tokens > 0
    by = {i.symbol: i for i in run.ideas}
    assert by["AAA"].verdict == "Buy" and by["AAA"].rank == 1 and by["AAA"].case["evidence"]
    assert by["SAP.DE"].verdict == "Watch" and "not an SEC filer" in " ".join(by["SAP.DE"].data_gaps)
    rej = {r.symbol: r for r in run.rejected}
    assert rej["BBB"].stage == "panel"
    assert rej["CCC"].stage == "checks" and "price behaviour" in rej["CCC"].reason
    assert "candidate for a NEW position" in llm.prompts[0] and "Candidate (not owned)" in llm.prompts[0]

    again = disc.run_discovery(cfg(), universe_provider(), store, disc.Holdings(n_stocks=5), llm=FakeLLM({}),
                               now=NOW)
    assert {r.symbol: r.stage for r in again.rejected}["BBB"] == "memory"
    assert "CCC" in {i.symbol for i in again.ideas}  # a failed check is not a verdict: reviewed again


def test_at_max_stocks_a_buy_must_name_what_it_replaces(tmp_path) -> None:
    llm = FakeLLM({"AAA": "Buy"})
    h = disc.Holdings(n_stocks=8, stock_names=["Old Co (OLD, Technology)"])
    run = disc.run_discovery(cfg(), universe_provider(), Store(tmp_path / "a.db"), h, llm=llm, now=NOW)
    assert {r.symbol: r.stage for r in run.rejected}["AAA"] == "checks"
    assert "maximum of 8 stocks" in llm.prompts[0] and "Old Co (OLD" in llm.prompts[0]


def test_discovery_can_be_turned_off(tmp_path) -> None:
    c = cfg()
    c.profile.behaviour.discovery_enabled = False
    run = disc.run_discovery(c, universe_provider(), Store(tmp_path / "a.db"), disc.Holdings(), now=NOW)
    assert run.ideas == [] and "turned off" in run.notes[0]


def test_adopt_saves_an_unconfirmed_thesis_and_digest_is_short(tmp_path) -> None:
    store = Store(tmp_path / "a.db")
    disc.run_discovery(cfg(), universe_provider(), store, disc.Holdings(), llm=FakeLLM({"SAP.DE": "Buy"}), now=NOW)
    run = disc.latest_run(store)
    idea = disc.find_idea(run, "SAP")
    v = disc.adopt(store, idea, now=NOW)
    assert v.ticker == "SAP" and v.status == "draft_unconfirmed"
    assert current_thesis(store, "SAP").thesis.why_own == "Quality compounder"
    text = disc.digest(run)
    assert text.startswith("Discovery (2026-12-06)") and "SAP.DE" in text and len(text) < 3000

    disc.run_discovery(cfg(), universe_provider(), store, disc.Holdings(), dry_run=True, now=NOW)
    with pytest.raises(ValueError, match="dry run"):
        disc.adopt(store, disc.latest_run(store)["ideas"][0])
