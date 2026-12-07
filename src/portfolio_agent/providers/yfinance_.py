"""Yahoo Finance via `yfinance` (free, no key). Unofficial API, so expect occasional gaps."""

from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from typing import Any

import pandas as pd

from portfolio_agent.providers.base import DataUnavailable, Financials, PriceHistory, Profile, now_utc

log = logging.getLogger(__name__)

# yfinance `info` key → our fundamentals key. Values are copied as-is (ratios are fractions).
_FUNDAMENTALS = {
    "marketCap": "market_cap",
    "trailingPE": "pe_trailing",
    "forwardPE": "pe_forward",
    "pegRatio": "peg",
    "priceToSalesTrailing12Months": "ps_ttm",
    "priceToBook": "pb",
    "enterpriseToEbitda": "ev_ebitda",
    "revenueGrowth": "revenue_growth_yoy",
    "earningsGrowth": "earnings_growth_yoy",
    "grossMargins": "gross_margin",
    "operatingMargins": "operating_margin",
    "profitMargins": "net_margin",
    "returnOnEquity": "roe",
    "debtToEquity": "debt_to_equity_pct",
    "freeCashflow": "free_cash_flow",
    "totalCash": "total_cash",
    "totalDebt": "total_debt",
    "beta": "beta",
    "dividendYield": "dividend_yield_pct",
    "fiftyTwoWeekHigh": "high_52w",
    "fiftyTwoWeekLow": "low_52w",
    "recommendationKey": "analyst_consensus",
    "numberOfAnalystOpinions": "analyst_count",
    "targetMeanPrice": "analyst_target_mean",
    "expenseRatio": "expense_ratio",
    "netExpenseRatio": "expense_ratio",
    "totalAssets": "fund_aum",
}


# Statement rows we keep (yfinance row label → our metric name).
_ANNUAL_ROWS = {
    "income_stmt": {"Total Revenue": "revenue", "Gross Profit": "gross_profit", "Operating Income": "operating_income",
                    "Net Income": "net_income", "Diluted EPS": "eps_diluted", "Research And Development": "rnd",
                    "Diluted Average Shares": "shares_diluted"},
    "cashflow": {"Operating Cash Flow": "operating_cash_flow", "Capital Expenditure": "capex",
                 "Free Cash Flow": "free_cash_flow", "Stock Based Compensation": "stock_comp",
                 "Repurchase Of Capital Stock": "buybacks"},
    "balance_sheet": {"Cash Cash Equivalents And Short Term Investments": "cash", "Total Debt": "total_debt",
                      "Stockholders Equity": "equity", "Ordinary Shares Number": "shares_outstanding"},
}
_QUARTERLY_ROWS = {"Total Revenue": "revenue", "Operating Income": "operating_income", "Net Income": "net_income",
                   "Diluted EPS": "eps_diluted", "Gross Profit": "gross_profit"}


def _rows(df: pd.DataFrame | None, wanted: dict[str, str]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    if df is None or df.empty:
        return out
    for theirs, ours in wanted.items():
        if theirs in df.index:
            vals = {str(pd.Timestamp(c).date()): float(v) for c, v in df.loc[theirs].items() if pd.notna(v)}
            if vals:
                out[ours] = vals
    return out


def _table(df: pd.DataFrame | None) -> dict[str, dict[str, float]]:
    """Small estimate tables (index = period like '0q', '+1y'; columns = fields) → {period: {field: value}}."""
    if df is None or getattr(df, "empty", True):
        return {}
    return {str(i): {str(c): float(v) for c, v in row.items() if pd.notna(v) and isinstance(v, (int, float))}
            for i, row in df.iterrows()}


class YFinanceProvider:
    name = "yfinance"

    def __init__(self) -> None:
        import yfinance  # imported lazily so tests and offline commands don't need it

        # yfinance logs HTTP errors straight to the terminal. We surface failures as DataUnavailable
        # (shown under "Data issues") instead, so its own logger is silenced.
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)
        self._yf = yfinance

    def history(self, symbol: str, days: int) -> PriceHistory:
        t = self._yf.Ticker(symbol)
        try:
            df = t.history(start=date.today() - timedelta(days=days), auto_adjust=True, raise_errors=True)
        except Exception as exc:  # yfinance raises many types
            raise DataUnavailable(f"{symbol}: {type(exc).__name__}: {exc}") from exc
        if df is None or df.empty:
            raise DataUnavailable(f"{symbol}: no price history returned")
        bars = pd.DataFrame(
            {
                "open": df["Open"].to_numpy(),
                "high": df["High"].to_numpy(),
                "low": df["Low"].to_numpy(),
                "close": df["Close"].to_numpy(),
                "volume": df["Volume"].to_numpy(),
            },
            index=pd.DatetimeIndex(pd.to_datetime([d.date() for d in df.index])),
        ).dropna(subset=["close"])
        bars = bars[~bars.index.duplicated(keep="last")]
        meta: dict[str, Any] = getattr(t, "history_metadata", None) or {}
        return PriceHistory(symbol=symbol, currency=meta.get("currency"), source=self.name,
                            fetched_at=now_utc(), bars=bars)

    def profile(self, symbol: str) -> Profile:
        t = self._yf.Ticker(symbol)
        info: dict[str, Any] = {}
        for attempt in range(3):  # Yahoo throttles bursts and then returns an empty profile; back off and retry
            try:
                info = t.info or {}
            except Exception as exc:
                if attempt == 2:
                    raise DataUnavailable(f"{symbol}: {type(exc).__name__}: {exc}") from exc
            if info.get("quoteType") is not None:
                break
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
        if not info or info.get("quoteType") is None:
            raise DataUnavailable(f"{symbol}: no profile returned")
        fundamentals = {ours: info[theirs] for theirs, ours in _FUNDAMENTALS.items() if info.get(theirs) is not None}
        if info.get("longBusinessSummary"):
            fundamentals["business_summary"] = str(info["longBusinessSummary"])[:1500]
        try:
            cal = t.calendar or {}
            dates = cal.get("Earnings Date") if isinstance(cal, dict) else None
            if dates:
                # Yahoo returns the *last* report date when the next one isn't scheduled yet,
                # so only future dates count as "next".
                upcoming = sorted(d for d in dates if d >= date.today())
                if upcoming:
                    fundamentals["next_earnings"] = str(upcoming[0])
                else:
                    fundamentals["last_earnings"] = str(max(dates))
        except Exception:  # calendar is often missing for ETFs and non-US listings
            log.debug("no calendar for %s", symbol)
        return Profile(
            symbol=symbol, source=self.name, fetched_at=now_utc(),
            name=info.get("longName") or info.get("shortName"),
            quote_type=info.get("quoteType"), sector=info.get("sector"), industry=info.get("industry"),
            country=info.get("country"), currency=info.get("currency"), exchange=info.get("exchange"),
            category=info.get("category"), fundamentals=fundamentals,
        )

    def financials(self, symbol: str) -> Financials:
        t = self._yf.Ticker(symbol)
        annual: dict[str, dict[str, float]] = {}
        try:
            for attr, rows in _ANNUAL_ROWS.items():
                annual |= _rows(getattr(t, attr), rows)
            quarterly = _rows(t.quarterly_income_stmt, _QUARTERLY_ROWS)
        except Exception as exc:
            raise DataUnavailable(f"{symbol}: financial statements: {type(exc).__name__}: {exc}") from exc
        if not annual:
            raise DataUnavailable(f"{symbol}: no financial statements returned")
        estimates: dict[str, Any] = {}
        for attr in ("eps_trend", "eps_revisions", "earnings_estimate", "revenue_estimate"):
            try:
                tbl = _table(getattr(t, attr))
                if tbl:
                    estimates[attr] = tbl
            except Exception:  # estimates are often missing outside the US
                log.debug("no %s for %s", attr, symbol)
        ccy = None
        try:
            ccy = (t.info or {}).get("financialCurrency")
        except Exception:
            pass
        return Financials(symbol=symbol, source=self.name, fetched_at=now_utc(), currency=ccy, annual=annual,
                          quarterly=quarterly, estimates=estimates)

    def screen(self, regions: list[str], min_market_cap: float, max_market_cap: float | None = None,
               size: int = 250) -> list[dict[str, Any]]:
        """Listed equities in `regions` (Yahoo region codes, e.g. 'us', 'de') above a market cap, largest first.

        Yahoo's screener is unofficial: it pages at 250 and its market cap is in the listing's currency, so callers
        treat the floor as a coarse pre-filter and check size again from the profile.
        """
        from yfinance import EquityQuery as Q

        parts = [Q("is-in", ["region", *regions]), Q("gt", ["intradaymarketcap", min_market_cap])]
        if max_market_cap is not None:
            parts.append(Q("lt", ["intradaymarketcap", max_market_cap]))
        query = Q("and", parts)
        out: list[dict[str, Any]] = []
        offset = 0
        while len(out) < size:
            try:
                res = self._yf.screen(query, offset=offset, size=min(250, size - len(out)),
                                      sortField="intradaymarketcap", sortAsc=False)
            except Exception as exc:
                raise DataUnavailable(f"screener: {type(exc).__name__}: {exc}") from exc
            quotes = (res or {}).get("quotes") or []
            for q in quotes:
                if q.get("symbol"):
                    out.append({"symbol": q["symbol"], "name": q.get("longName") or q.get("shortName"),
                                "market_cap": q.get("marketCap"), "currency": q.get("currency"),
                                "quote_type": q.get("quoteType")})
            if len(quotes) < 250:
                break
            offset += len(quotes)
        if not out:
            raise DataUnavailable("screener returned no results")
        return out[:size]
