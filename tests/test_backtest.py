from dataclasses import replace
from datetime import UTC, date, datetime

from portfolio_agent.cache.store import Store
from portfolio_agent.config import AppConfig
from portfolio_agent.reco import PositionFacts, assess_position, log_recommendations
from portfolio_agent.reco.backtest import backtest


def _bars(store: Store, symbol: str, closes: dict[str, float]) -> None:
    store.conn.executemany("INSERT INTO price_bars VALUES (?,?,?,?,?,?,?,?,?)",
                           [(symbol, d, "t", c, c, c, c, 1, "2026-01-01") for d, c in closes.items()])


def _rec(ticker: str, action: str, symbol: str | None, when: datetime):
    f = PositionFacts(ticker=ticker, symbol=symbol, price=1.0, price_as_of=date(2026, 1, 5), price_stale=False)
    return replace(assess_position(f, AppConfig(), when), action=action, confidence="medium")


def test_forward_returns_hit_rate_and_skips() -> None:
    store = Store(":memory:")
    t0 = datetime(2026, 1, 5, 20, tzinfo=UTC)
    _bars(store, "AAA", {"2026-01-05": 100, "2026-01-10": 90, "2026-01-25": 80})
    _bars(store, "^GSPC", {"2026-01-05": 1000, "2026-01-10": 1010, "2026-01-25": 1050})
    log_recommendations(store, [_rec("AAA", "Trim", "AAA", t0),           # Trim; stock then fell: a hit
                                _rec("OLD", "Trim", None, t0),            # logged without a symbol
                                replace(_rec("UNR", "Hold", "AAA", t0), action=None)])  # unreviewed: no call
    res = backtest(store, (5, 20, 60), now=datetime(2026, 2, 1, tzinfo=UTC))
    by = {o.horizon_days: o for o in res.outcomes}
    assert set(by) == {5, 20} and by[5].action == "Trim"
    assert round(by[5].ret, 4) == -0.10 and round(by[5].bench_ret, 4) == 0.01 and by[5].hit is True
    assert round(by[20].excess, 4) == round(-0.20 - 0.05, 4)
    assert res.skipped == {"no symbol recorded": 1, "horizon not elapsed": 1}
    s = {(r["action"], r["horizon"]): r for r in res.summary()}
    assert s[("Trim", 5)]["hit_rate"] == 1.0 and s[("Trim", 5)]["n"] == 1


def test_empty_log_is_fine() -> None:
    assert backtest(Store(":memory:")).outcomes == []
