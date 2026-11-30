import math
from datetime import date

import numpy as np
import pandas as pd
import pytest
from fakes import bars_from_close, bdays, geometric

from portfolio_agent.analytics.price_adjust import SplitEvent, repair_unadjusted_splits
from portfolio_agent.analytics.technicals import compute_technicals, period_return, rsi, sma, ytd_return
from portfolio_agent.portfolio.metrics import (
    concentration,
    group_weights,
    holdings_value_series,
    max_drawdown,
    risk_metrics,
    to_base_series,
    top_correlations,
)


def test_sma_and_rsi_extremes() -> None:
    up = geometric(100, 0.01, 60)
    assert sma(up, 3) == pytest.approx(up.iloc[-3:].mean())
    assert sma(up, 100) is None
    assert rsi(up) == 100.0
    assert rsi(geometric(100, -0.01, 60)) == pytest.approx(0.0)
    assert rsi(up.iloc[:10]) is None


def test_rsi_balanced_is_50() -> None:
    s = pd.Series([100, 101] * 40, index=bdays(80), dtype=float)
    # Wilder smoothing weights the latest move; this series ends on an up-tick, so it sits slightly above 50.
    assert rsi(s) == pytest.approx(50, abs=3)


def test_period_and_ytd_returns() -> None:
    s = geometric(100, 0.001, 400)
    r = period_return(s, 30)
    past = s[s.index <= s.index[-1] - pd.Timedelta(days=30)].iloc[-1]
    assert r == pytest.approx(s.iloc[-1] / past - 1)
    ytd = ytd_return(s)
    prev = s[s.index < pd.Timestamp("2026-01-01")].iloc[-1]
    assert ytd == pytest.approx(s.iloc[-1] / prev - 1)
    assert period_return(s.iloc[:5], 30) is None


def test_compute_technicals_uptrend() -> None:
    t = compute_technicals(bars_from_close(geometric(50, 0.002, 300)))
    assert t.trend.startswith("uptrend")
    assert t.pct_from_52w_high == pytest.approx(0)
    assert t.volume_vs_20d == pytest.approx(1.0)
    assert t.volatility_ann == pytest.approx(0, abs=1e-9)


def test_max_drawdown() -> None:
    s = pd.Series([100, 120, 60, 90, 130], index=bdays(5), dtype=float)
    assert max_drawdown(s) == pytest.approx(-0.5)


def test_risk_metrics_beta_and_vol() -> None:
    rng = np.random.default_rng(7)
    b_rets = rng.normal(0.0004, 0.01, 300)
    idx = bdays(301)
    bench = pd.Series(100 * np.cumprod(np.r_[1, 1 + b_rets]), index=idx)
    port = pd.Series(100 * np.cumprod(np.r_[1, 1 + 2 * b_rets]), index=idx)  # exactly 2× benchmark returns
    m = risk_metrics(port, bench, risk_free_rate=0.02)
    assert m.beta == pytest.approx(2.0, rel=1e-9)
    assert m.correlation_to_benchmark == pytest.approx(1.0)
    assert m.volatility_ann == pytest.approx(np.std(2 * b_rets, ddof=1) * math.sqrt(252))
    expected_sharpe = (np.mean(2 * b_rets) * 252 - 0.02) / (np.std(2 * b_rets, ddof=1) * math.sqrt(252))
    assert m.sharpe == pytest.approx(expected_sharpe)
    assert set(m.returns) == {"1M", "3M", "6M", "YTD", "1Y"}


def test_to_base_series_and_alignment() -> None:
    idx = bdays(5)
    usd = pd.Series([110.0] * 5, index=idx)
    fx = pd.Series([1.10, 1.10, 1.00, 1.00, 1.25], index=idx)  # USD per EUR
    eur = to_base_series(usd, fx)
    assert list(eur.round(6)) == [100, 100, 110, 110, 88]
    # Missing FX days are forward-filled (e.g. holiday mismatch).
    fx_gap = fx.drop(idx[2])
    assert to_base_series(usd, fx_gap).iloc[2] == pytest.approx(100)


def test_holdings_value_series_ffill_and_trim() -> None:
    a = pd.Series([10.0, 11, 12, 13], index=bdays(4))
    b = pd.Series([5.0, 6], index=bdays(2))  # starts later
    v = holdings_value_series({"A": 2, "B": 10}, {"A": a, "B": b})
    assert len(v) == 2
    assert list(v.sum(axis=1)) == [24 + 50, 26 + 60]


def test_concentration_and_grouping() -> None:
    c = concentration({"A": 0.5, "B": 0.25, "C": 0.25})
    assert c["hhi"] == pytest.approx(0.375)
    assert c["effective_n"] == pytest.approx(1 / 0.375)
    assert c["top1"] == 0.5
    g = group_weights({"A": 0.5, "B": 0.25, "C": 0.25}, {"A": "Tech", "B": "Tech"})
    assert g == {"Tech": 0.75, "Unknown": 0.25}


def test_top_correlations() -> None:
    rng = np.random.default_rng(1)
    r = rng.normal(0, 0.01, 100)
    idx = bdays(101)
    a = pd.Series(np.cumprod(np.r_[1, 1 + r]), index=idx)
    b = pd.Series(np.cumprod(np.r_[1, 1 + r * 1.5]), index=idx)
    c = pd.Series(np.cumprod(np.r_[1, 1 + rng.normal(0, 0.01, 100)]), index=idx)
    pairs = top_correlations(pd.DataFrame({"A": a, "B": b, "C": c}))
    assert pairs[0][:2] == ("A", "B") and pairs[0][2] == pytest.approx(1.0)


def test_repair_unadjusted_split_like_real_case() -> None:
    """Mirrors a real case: an unadjusted 1:60 jump on 2026-11-16, split booked 2026-11-23."""
    idx = pd.bdate_range("2026-11-02", "2026-11-30")
    close = pd.Series(4.8, index=idx)
    close[close.index < "2026-11-16"] = 4.8 * 60
    fixed, notes = repair_unadjusted_splits(bars_from_close(close), [SplitEvent(date(2026, 11, 23), 60.0)])
    assert fixed["close"].max() == pytest.approx(4.8)
    assert fixed["volume"].iloc[0] == pytest.approx(60_000_000)
    assert len(notes) == 1 and "2026-11-16" in notes[0]


def test_repair_leaves_adjusted_history_alone_and_flags_unexplained_jumps() -> None:
    adjusted = bars_from_close(geometric(10, 0.001, 30))
    out, notes = repair_unadjusted_splits(adjusted, [SplitEvent(date(2026, 11, 20), 10.0)])
    pd.testing.assert_frame_equal(out, adjusted)
    assert notes == []

    idx = bdays(10)
    jumpy = pd.Series([10.0] * 5 + [3.0] * 5, index=idx)
    _, notes = repair_unadjusted_splits(bars_from_close(jumpy), [])
    assert len(notes) == 1 and "unexplained -70%" in notes[0]
