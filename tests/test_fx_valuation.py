from decimal import Decimal

import pytest
from conftest import approx

from portfolio_agent.ingest.revolut_csv import parse_revolut_csv
from portfolio_agent.portfolio.fx import StaticFxRates, split_return
from portfolio_agent.portfolio.ledger import build_portfolio
from portfolio_agent.portfolio.valuation import value_portfolio


def test_split_return_decomposition() -> None:
    # Cost 600 USD bought at 1.08 USD/EUR (555.5556 EUR); now worth 750 USD at 1.05.
    s = split_return(Decimal(600), Decimal(600) / Decimal("1.08"), Decimal(750), Decimal("1.05"))
    assert approx(s.local_return, "0.25")
    assert approx(s.fx_return, "0.028571")  # USD strengthened vs EUR → positive for an EUR investor
    assert approx(s.total_return_base, "0.285714")
    assert approx(s.pnl_base, "158.7302")
    assert approx(s.price_effect_base, "142.8571")
    assert approx(s.fx_effect_base, "15.8730")
    # The additive decomposition is exact.
    assert s.price_effect_base + s.fx_effect_base == pytest.approx(s.pnl_base, abs=Decimal("1e-20"))
    # So is the multiplicative identity.
    assert (1 + s.local_return) * (1 + s.fx_return) - 1 == pytest.approx(s.total_return_base, abs=Decimal("1e-20"))


def test_split_return_fx_loss() -> None:
    # Flat stock price, USD weakens from 1.00 to 1.25 USD/EUR → −20% in EUR, all FX.
    s = split_return(Decimal(100), Decimal(100), Decimal(100), Decimal("1.25"))
    assert s.local_return == 0
    assert approx(s.total_return_base, "-0.2")
    assert s.price_effect_base == 0
    assert approx(s.fx_effect_base, "-20")


def test_split_return_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        split_return(Decimal(0), Decimal(1), Decimal(1), Decimal(1))


def test_value_portfolio(v2_csv) -> None:
    res = parse_revolut_csv(v2_csv)
    pf = build_portfolio(res.transactions, "EUR")
    fx = StaticFxRates("EUR", {"USD": Decimal("1.05")})
    val = value_portfolio(pf, {"AAPL": Decimal(150), "MSFT": Decimal(210)}, fx)

    aapl = next(v for v in val.positions if v.ticker == "AAPL")
    assert aapl.market_value_local == Decimal(750)
    assert approx(aapl.market_value_base, "714.2857")
    assert aapl.unrealised_pnl_local == Decimal(150)
    assert approx(aapl.unrealised_pnl_base, "158.7302")

    msft = next(v for v in val.positions if v.ticker == "MSFT")
    assert msft.market_value_local == Decimal(840)  # 4 shares after the split × 210
    assert approx(msft.market_value_base, "800.0000")

    assert approx(val.invested_value_base, "1514.2857")
    assert approx(aapl.weight, "0.471698")
    assert approx(val.cash_base, "1382.2667")  # 1451.38 / 1.05
    assert approx(val.total_value_base, "2896.5524")
    assert approx(val.realised_pnl_base, "357.7834")
    assert val.missing == []


def test_value_portfolio_reports_missing_price(v2_csv) -> None:
    pf = build_portfolio(parse_revolut_csv(v2_csv).transactions, "EUR")
    val = value_portfolio(pf, {"AAPL": Decimal(150)}, StaticFxRates("EUR", {"USD": Decimal("1.05")}))
    assert val.invested_value_base is None  # never a partial total presented as complete
    assert "MSFT: no price" in val.missing
