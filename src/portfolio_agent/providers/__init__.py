from portfolio_agent.providers.base import (
    DataUnavailable,
    MarketDataProvider,
    PriceHistory,
    Profile,
)


def get_provider(name: str) -> MarketDataProvider:
    """Instantiate a market data provider by config name."""
    if name == "yfinance":
        from portfolio_agent.providers.yfinance_ import YFinanceProvider

        return YFinanceProvider()
    raise ValueError(f"Unknown market data provider {name!r}. Available: yfinance "
                     "(Finnhub / Alpha Vantage / Twelve Data can be added behind the same interface)")


__all__ = ["DataUnavailable", "MarketDataProvider", "PriceHistory", "Profile", "get_provider"]
