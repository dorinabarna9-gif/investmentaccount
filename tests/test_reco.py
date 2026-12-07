"""Flags only ask for a review. No threshold, price move or indicator produces an action."""

from datetime import UTC, date, datetime
from decimal import Decimal

from fakes import FakeProvider, geometric, profile

from portfolio_agent.assessment import assess
from portfolio_agent.cache.store import Store
from portfolio_agent.config import AppConfig
from portfolio_agent.models import Transaction, TxType
from portfolio_agent.portfolio.ledger import build_portfolio
from portfolio_agent.reco import PositionFacts, assess_position, build_facts, log_recommendations, recent
from portfolio_agent.reco.engine import review_flags

NOW = datetime(2026, 11, 30, 22, tzinfo=UTC)
CFG = AppConfig()


def facts(**kw) -> PositionFacts:
    base = {"ticker": "AAA", "weight": 0.10, "pnl_vs_cost": 0.05, "price": 100.0, "price_as_of": date(2026, 11, 30),
            "price_stale": False, "trend": "mixed (above 200d, below 50d)", "rsi14": 50.0, "from_52w_high": -0.05}
    return PositionFacts(**{**base, **kw})


def test_no_signal_ever_produces_an_action() -> None:
    extremes = [
        {"trend": "downtrend (price < 50d < 200d)", "ret_3m": -0.40, "rsi14": 15.0, "pnl_vs_cost": -0.45},
        {"trend": "uptrend (price > 50d > 200d)", "ret_3m": 0.60, "rsi14": 88.0, "pnl_vs_cost": 1.5},
        {"weight": 0.45}, {"from_52w_high": -0.60}, {"last_move": -0.15, "volume_ratio": 6.0},
    ]
    for kw in extremes:
        r = assess_position(facts(**kw), CFG, NOW)
        assert r.action is None and r.confidence is None, kw


def test_cost_basis_drawdown_raises_no_flag() -> None:
    r = assess_position(facts(pnl_vs_cost=-0.45, from_52w_high=-0.10), CFG, NOW)
    assert not r.needs_review and r.flags == []


def test_large_drawdown_from_high_flags_a_review_only() -> None:
    r = assess_position(facts(from_52w_high=-0.30), CFG, NOW)
    assert r.needs_review and [f.rule for f in r.flags] == ["large_drawdown"] and r.action is None


def test_rsi_and_momentum_raise_no_review() -> None:
    r = assess_position(facts(rsi14=85.0, trend="uptrend (price > 50d > 200d)", ret_3m=0.5), CFG, NOW)
    assert not r.needs_review and r.action is None


def test_overweight_gives_a_concentration_note_not_a_trim() -> None:
    r = assess_position(facts(weight=0.31), CFG, NOW)
    assert r.action is None and r.needs_review
    assert any("Consider trimming for concentration" in n and "tax" in n for n in r.notes)
    assert assess_position(facts(weight=0.31, is_etf=True), CFG, NOW).flags == []  # ETFs uncapped by default


def test_mandate_is_stated_as_your_preference() -> None:
    cfg = AppConfig.model_validate({"profile": {"style": {"exclusions": ["aaa"]}}})
    r = assess_position(facts(), cfg, NOW)
    assert r.action is None and r.flags[0].rule == "mandate"
    assert any("not a market view" in n for n in r.notes)


def test_sector_exclusion_and_profile_limits_drive_the_flags() -> None:
    by_sector = AppConfig.model_validate({"profile": {"style": {"exclusions": ["technology"]}}})
    assert [f.rule for f in review_flags(facts(sector="Technology"), by_sector, NOW.date())][:1] == ["mandate"]
    tight = AppConfig.model_validate({"profile": {"limits": {"max_position_weight": 0.05,
                                                             "review_drawdown_from_high": -0.10}}})
    rules = {f.rule for f in review_flags(facts(weight=0.06, from_52w_high=-0.12), tight, NOW.date())}
    assert {"concentration", "large_drawdown"} <= rules
    assert review_flags(facts(weight=0.06, from_52w_high=-0.12), CFG, NOW.date()) == []


def test_missing_data_is_reported_not_filled() -> None:
    r = assess_position(PositionFacts(ticker="ZZZ"), CFG, NOW)
    assert r.action is None and "no price" in r.data_gaps


def test_log_roundtrip_unreviewed() -> None:
    store = Store(":memory:")
    log_recommendations(store, [assess_position(facts(weight=0.31), CFG, NOW), assess_position(facts(ticker="BBB"), CFG, NOW)])
    rows = recent(store)
    assert [r["ticker"] for r in rows] == ["BBB", "AAA"]
    assert rows[1]["action"] == "(not reviewed)" and rows[1]["flags"][0]["rule"] == "concentration"


def test_facts_from_assessment_end_to_end() -> None:
    def buy(t: str, qty: str, px: str) -> Transaction:
        return Transaction(timestamp=datetime(2026, 1, 5, tzinfo=UTC), ticker=t, type=TxType.BUY, raw_type="BUY - MARKET",
                           quantity=Decimal(qty), price=Decimal(px), amount=Decimal(qty) * Decimal(px), currency="EUR",
                           fx_rate=Decimal(1))

    pf = build_portfolio([buy("BIG", "100", "10"), buy("SML", "10", "10")], "EUR")
    fake = FakeProvider(
        {"BIG": (geometric(10, 0.002, 260), "EUR"), "SML": (geometric(10, -0.002, 260), "EUR"),
         "^GSPC": (geometric(100, 0.0005, 260), "USD"), "EURUSD=X": (geometric(1.1, 0, 260), "USD")},
        {"BIG": profile("BIG", quote_type="EQUITY", sector="Technology", name="Big Co"),
         "SML": profile("SML", quote_type="EQUITY", sector="Energy", name="Small Co")})
    cfg = AppConfig(symbols={"BIG": "BIG", "SML": "SML"})
    a = assess(pf, cfg, fake, now=NOW, include_macro=False)
    by = {f.ticker: f for f in build_facts(a, pf, cfg)}
    assert by["BIG"].weight > 0.9 and by["BIG"].name == "Big Co" and by["SML"].from_52w_high < -0.3
    r = assess_position(by["BIG"], cfg, NOW)
    assert r.action is None and {"concentration", "sector_concentration"} <= {f.rule for f in r.flags}
