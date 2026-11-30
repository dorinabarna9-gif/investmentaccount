"""Cache, symbol resolution and the full assessment, all offline with a fake provider."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pandas as pd
import pytest
from fakes import FakeProvider, geometric, profile

from portfolio_agent.assessment import assess, fresh_history
from portfolio_agent.cache.store import CachedProvider, Store
from portfolio_agent.config import AppConfig
from portfolio_agent.models import Transaction, TxType
from portfolio_agent.portfolio.ledger import build_portfolio
from portfolio_agent.providers.base import DataUnavailable
from portfolio_agent.symbols import resolve_symbol


def test_cache_hit_ttl_and_stale_fallback() -> None:
    fake = FakeProvider({"AAA": (geometric(10, 0.01, 50), "USD")})
    cp = CachedProvider(fake, Store(":memory:"), history_ttl=timedelta(hours=1))
    h1 = cp.history("AAA", 30)
    h2 = cp.history("AAA", 30)
    assert fake.calls.count(("history", "AAA")) == 1  # second call served from cache
    pd.testing.assert_series_equal(h1.bars["close"], h2.bars["close"], check_freq=False, check_names=False)
    assert h2.currency == "USD" and not h2.stale

    # Expired entry + provider failure → last copy, flagged stale.
    cp.history_ttl = timedelta(0)
    del fake.series["AAA"]
    h3 = cp.history("AAA", 30)
    assert h3.stale
    assert h3.last_close == pytest.approx(h1.last_close)
    with pytest.raises(DataUnavailable):
        cp.history("NEVER", 30)


def test_cache_archives_bars_for_backtesting() -> None:
    fake = FakeProvider({"AAA": (geometric(10, 0.01, 20), "USD")})
    store = Store(":memory:")
    CachedProvider(fake, store).history("AAA", 60)
    n = store.conn.execute("SELECT COUNT(*) FROM price_bars WHERE symbol='AAA'").fetchone()[0]
    assert n == 20


def test_profile_roundtrip_through_cache() -> None:
    fake = FakeProvider({}, {"X": profile("X", sector="Technology", fundamentals={"pe_trailing": 30.5})})
    cp = CachedProvider(fake, Store(":memory:"))
    cp.profile("X")
    p = cp.profile("X")
    assert fake.calls.count(("profile", "X")) == 1
    assert p.sector == "Technology" and p.fundamentals["pe_trailing"] == 30.5


def test_symbol_resolution_rules() -> None:
    fake = FakeProvider({
        "ETFA.DE": (geometric(130, 0, 10), "EUR"),
        "SAME.DE": (geometric(900, 0, 10), "EUR"),   # same ticker, wrong product (price far off)
        "SAME.AS": (geometric(45, 0, 10), "EUR"),
        "GBPX.DE": (geometric(10, 0, 10), "GBP"),
    })
    assert resolve_symbol("BRK.B", "USD", fake, {}).symbol == "BRK-B"
    assert resolve_symbol("etfa", "EUR", fake, {"ETFA": "PINNED.X"}).method == "config"
    r = resolve_symbol("ETFA", "EUR", fake, {}, Decimal("134.58"))
    assert (r.symbol, r.method) == ("ETFA.DE", "auto")
    r = resolve_symbol("SAME", "EUR", fake, {}, Decimal(50))
    assert r.symbol == "SAME.AS"  # .DE rejected by the price sanity band
    r = resolve_symbol("GBPX", "EUR", fake, {}, Decimal(10))
    assert r.symbol is None and "trades in GBP" in r.note


def test_fresh_history_merges_newer_short_window() -> None:
    long = geometric(1.10, 0, 300, end=pd.Timestamp("2026-11-27"))
    short = geometric(1.08, 0, 10, end=pd.Timestamp("2026-11-30"))

    class TwoWindow(FakeProvider):
        def history(self, symbol, days):
            self.series[symbol] = (short, "USD") if days == 14 else (long, "USD")
            return super().history(symbol, days)

    h = fresh_history(TwoWindow({}), "EURUSD=X", 375)
    assert h.as_of.date().isoformat() == "2026-11-30"
    assert h.last_close == pytest.approx(1.08)
    assert len(h.bars) > 250


def _tx(day: str, type_: TxType, ticker: str | None, qty: str | None, amount: str, ccy: str, fx: str) -> Transaction:
    return Transaction(timestamp=datetime.fromisoformat(day).replace(tzinfo=UTC), type=type_, raw_type=str(type_),
                       ticker=ticker, quantity=Decimal(qty) if qty else None, amount=Decimal(amount),
                       currency=ccy, fx_rate=Decimal(fx))


def test_full_assessment_offline() -> None:
    pf = build_portfolio([
        _tx("2025-01-02", TxType.CASH_TOP_UP, None, None, "1100", "USD", "1.10"),
        _tx("2025-01-02", TxType.BUY, "AAA", "10", "1000", "USD", "1.10"),   # 909.09 EUR cost
        _tx("2025-01-03", TxType.CASH_TOP_UP, None, None, "500", "EUR", "1"),
        _tx("2025-01-03", TxType.BUY, "ETFX", "5", "500", "EUR", "1"),
    ])
    fake = FakeProvider(
        {
            "AAA": (geometric(100, 0.0005, 300), "USD"),
            "ETFX.DE": (geometric(100, 0.0002, 300), "EUR"),
            "EURUSD=X": (geometric(1.05, 0, 300), "USD"),
            "^GSPC": (geometric(5000, 0.0004, 300), "USD"),
        },
        {"AAA": profile("AAA", quote_type="EQUITY", sector="Technology", country="United States"),
         "ETFX.DE": profile("ETFX.DE", quote_type="ETF")},
    )
    a = assess(pf, AppConfig(), fake, now=datetime(2026, 11, 30, 23, tzinfo=UTC), include_macro=False)

    aaa = next(p for p in a.valuation.positions if p.ticker == "AAA")
    last = 100 * 1.0005 ** 299
    assert float(aaa.market_value_local) == pytest.approx(10 * last)
    assert float(aaa.market_value_base) == pytest.approx(10 * last / 1.05)
    # FX effect: USD strengthened from 1.10 to 1.05 per EUR on 1000 USD of cost.
    assert float(aaa.split.fx_effect_base) == pytest.approx(1000 / 1.05 - 1000 / 1.10)
    assert float(a.valuation.cash_base) == pytest.approx(100 / 1.05)

    assert a.resolutions["ETFX"].symbol == "ETFX.DE"
    assert a.allocation["sector"] == pytest.approx(
        {"Technology": float(aaa.weight), "ETF (no look-through)": 1 - float(aaa.weight)})
    assert a.allocation["currency"].keys() == {"USD", "EUR"}
    assert a.risk is not None and a.risk.beta is not None
    assert a.issues == []
    assert "fake:EURUSD=X" in a.sources


def test_assessment_reports_missing_data_instead_of_guessing() -> None:
    pf = build_portfolio([
        _tx("2025-01-02", TxType.BUY, "GONE", "1", "100", "USD", "1.10"),
    ])
    fake = FakeProvider({"EURUSD=X": (geometric(1.05, 0, 300), "USD")})
    a = assess(pf, AppConfig(), fake, now=datetime(2026, 11, 30, 23, tzinfo=UTC), include_macro=False)
    assert a.valuation.invested_value_base is None
    assert any("GONE" in i and "no price data" in i for i in a.issues)


def test_stale_prices_are_flagged() -> None:
    pf = build_portfolio([_tx("2025-01-02", TxType.BUY, "OLD", "1", "100", "EUR", "1")])
    fake = FakeProvider({"OLD": (geometric(100, 0, 100, end=pd.Timestamp("2026-11-10")), "USD")})
    cfg = AppConfig(symbols={"OLD": "OLD"})
    pf.positions["OLD"].currency = "USD"
    a = assess(pf, cfg, fake, now=datetime(2026, 11, 30, tzinfo=UTC), include_macro=False)
    assert any("OLD: price is stale (as of 2026-11-10)" in i for i in a.issues)
