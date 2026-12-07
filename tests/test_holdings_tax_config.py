from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from conftest import approx

from portfolio_agent.config import AppConfig, load_config
from portfolio_agent.ingest import load_transactions
from portfolio_agent.portfolio.ledger import build_portfolio
from portfolio_agent.portfolio.tax import tax_flags

ROOT = Path(__file__).parent.parent


def test_holdings_yaml_example() -> None:
    res = load_transactions(str(ROOT / "holdings.example.yaml"), base_currency="EUR")
    pf = build_portfolio(res.transactions, "EUR", initial_warnings=res.warnings)
    aapl = pf.positions["AAPL"]
    assert aapl.quantity == Decimal(10)
    assert aapl.cost_basis_local == Decimal("1854.00")
    assert approx(aapl.cost_basis_base, "1710.3321")
    assert pf.positions["ASML.AS"].cost_basis_base == Decimal("1740.00")
    assert pf.cash == {"USD": Decimal("250.00"), "EUR": Decimal(0)}
    assert res.warnings == []


def test_holdings_yaml_missing_fx_warns(tmp_path: Path) -> None:
    f = tmp_path / "h.yaml"
    f.write_text("positions:\n  - {ticker: msft, quantity: 1, avg_price: 400, currency: usd, buy_date: 2024-01-01}\n")
    res = load_transactions(str(f))
    pf = build_portfolio(res.transactions, "EUR")
    assert pf.positions["MSFT"].cost_basis_base is None
    assert any("no fx_rate" in w.message for w in res.warnings)


def test_tax_flags(v2_csv) -> None:
    res = load_transactions(str(v2_csv))
    pf = build_portfolio(res.transactions, "EUR")
    now = datetime(2024, 12, 20, tzinfo=UTC)  # AAPL lot opened 2024-02-01 → 365 days on 2025-01-31
    flags = tax_flags(pf, now=now, holding_thresholds_days=(365,), lookahead_days=60)
    kinds = {(f.kind, f.ticker) for f in flags}
    assert ("realised_gain", "AAPL") in kinds
    assert ("holding_period", "AAPL") in kinds
    assert ("dividends", None) in kinds
    # Nothing is flagged for other years.
    assert tax_flags(pf, now=datetime(2026, 6, 1, tzinfo=UTC), holding_thresholds_days=(365,)) == []


def test_config_defaults_match_profile(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "does-not-exist.yaml")
    assert cfg == AppConfig()
    assert cfg.base_currency == "EUR"
    assert cfg.profile.risk.max_tolerated_drawdown_pct == 30
    assert cfg.risk is cfg.profile.limits
    assert cfg.risk.max_position_weight == 0.20
    assert cfg.alerts.channel == "telegram"
    example = load_config(ROOT / "config.example.yaml")
    assert example.model_copy(update={"profile": AppConfig().profile}) == AppConfig()  # the example documents the defaults
    # ...and the committed profile file says what the built-in defaults say.
    assert example.profile == AppConfig().profile


def test_risk_and_profile_keys_moved_out_of_config(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text("risk:\n  max_position_weight: 0.5\n")
    with pytest.raises(ValueError, match="investor_profile.yaml"):
        load_config(tmp_path / "config.yaml")
