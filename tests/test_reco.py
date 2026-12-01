"""Recommendation engine: each rule fires on its own number, gaps lower confidence, and the log round-trips."""

from datetime import UTC, date, datetime
from decimal import Decimal

from fakes import FakeProvider, geometric, profile

from portfolio_agent.assessment import assess
from portfolio_agent.cache.store import Store
from portfolio_agent.config import AppConfig
from portfolio_agent.models import Transaction, TxType
from portfolio_agent.portfolio.ledger import build_portfolio
from portfolio_agent.reco import (
    PositionFacts,
    build_facts,
    log_recommendations,
    recent,
    recommend,
)

NOW = datetime(2026, 11, 30, 22, tzinfo=UTC)
CFG = AppConfig()


def facts(**kw) -> PositionFacts:
    base = {"ticker": "AAA", "weight": 0.10, "pnl_vs_cost": 0.05, "price": 100.0, "price_as_of": date(2026, 11, 30),
            "price_stale": False, "trend": "mixed (above 200d, below 50d)", "rsi14": 50.0}
    return PositionFacts(**{**base, **kw})


def test_quiet_position_is_hold() -> None:
    r = recommend(facts(), CFG, NOW)
    assert r.action == "Hold" and not r.flags and r.data_gaps == []


def test_concentration_trims_single_stock_but_not_etf() -> None:
    r = recommend(facts(weight=0.31), CFG, NOW)
    assert r.action == "Trim" and r.confidence == "high"
    assert "31.0%" in r.reasons[0] and "20%" in r.reasons[0]
    assert recommend(facts(weight=0.31, is_etf=True), CFG, NOW).action == "Hold"  # ETFs uncapped by default
    capped = AppConfig.model_validate({"risk": {"max_etf_weight": 0.25}})
    assert recommend(facts(weight=0.31, is_etf=True), capped, NOW).action == "Trim"


def test_stop_loss_and_review_levels() -> None:
    assert recommend(facts(pnl_vs_cost=-0.22), CFG, NOW).action == "Sell"
    r = recommend(facts(pnl_vs_cost=-0.12), CFG, NOW)
    assert r.action == "Hold" and [f.rule for f in r.flags] == ["review_cost"]


def test_excluded_ticker_is_sell() -> None:
    cfg = AppConfig.model_validate({"profile": {"excluded_tickers": ["aaa"]}})
    assert recommend(facts(), cfg, NOW).action == "Sell"


def test_buy_more_needs_clean_slate() -> None:
    strong = {"trend": "uptrend (price > 50d > 200d)", "ret_3m": 0.2, "weight": 0.05}
    assert recommend(facts(**strong), CFG, NOW).action == "Buy more"
    assert recommend(facts(**strong, next_earnings=date(2026, 12, 2)), CFG, NOW).action == "Hold"  # earnings soon
    assert recommend(facts(**strong, price_stale=True), CFG, NOW).action == "Hold"  # stale data blocks buying
    assert recommend(facts(**{**strong, "weight": 0.15}), CFG, NOW).action == "Hold"  # already near the cap


def test_weak_signals_only_trim_with_low_confidence() -> None:
    r = recommend(facts(trend="downtrend (price < 50d < 200d)", ret_3m=-0.2), CFG, NOW)
    assert r.action == "Trim" and r.confidence == "low" and r.score == -2


def test_missing_data_is_reported_not_filled() -> None:
    r = recommend(PositionFacts(ticker="ZZZ"), CFG, NOW)
    assert r.action == "Hold" and r.confidence == "low"
    assert any("no price" in g for g in r.data_gaps) and any("weight unknown" in g for g in r.data_gaps)


def test_log_roundtrip() -> None:
    store = Store(":memory:")
    log_recommendations(store, [recommend(facts(weight=0.31), CFG, NOW), recommend(facts(ticker="BBB"), CFG, NOW)])
    rows = recent(store)
    assert [r["ticker"] for r in rows] == ["BBB", "AAA"]
    only = recent(store, "aaa")
    assert len(only) == 1 and only[0]["action"] == "Trim" and only[0]["price"] == 100.0
    assert only[0]["flags"][0]["rule"] == "max_weight"


def test_facts_from_assessment_end_to_end() -> None:
    def buy(t: str, qty: str, px: str) -> Transaction:
        total = Decimal(qty) * Decimal(px)
        return Transaction(timestamp=datetime(2026, 1, 5, tzinfo=UTC), ticker=t, type=TxType.BUY, raw_type="BUY - MARKET", quantity=Decimal(qty),
                           price=Decimal(px), amount=total, currency="EUR", fx_rate=Decimal(1))

    pf = build_portfolio([buy("BIG", "100", "10"), buy("SML", "10", "10")], "EUR")
    fake = FakeProvider(
        {"BIG": (geometric(10, 0.002, 260), "EUR"), "SML": (geometric(10, -0.002, 260), "EUR"),
         "^GSPC": (geometric(100, 0.0005, 260), "USD"), "EURUSD=X": (geometric(1.1, 0, 260), "USD")},
        {"BIG": profile("BIG", quote_type="EQUITY", sector="Technology", name="Big Co"),
         "SML": profile("SML", quote_type="EQUITY", sector="Energy", name="Small Co")})
    cfg = AppConfig(symbols={"BIG": "BIG", "SML": "SML"})
    a = assess(pf, cfg, fake, now=NOW, include_macro=False)
    by = {f.ticker: f for f in build_facts(a, pf, cfg)}
    assert by["BIG"].weight > 0.9 and by["BIG"].sector_weight > 0.9
    assert by["BIG"].trend.startswith("uptrend") and by["SML"].trend.startswith("downtrend")
    assert by["BIG"].pnl_vs_cost > 0 > by["SML"].pnl_vs_cost
    r = recommend(by["BIG"], cfg, NOW)
    assert r.action == "Trim" and {"max_weight", "max_sector"} <= {f.rule for f in r.flags}
