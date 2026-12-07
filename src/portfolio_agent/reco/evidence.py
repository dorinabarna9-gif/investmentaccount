"""The evidence pack a thesis review may cite. Every item has an id, a source and a date.

Prefixes tell the reviewer (and the validator) what kind of evidence it is:
  P  price and market behaviour: context only, never sufficient for an action
  D  reported fundamentals and valuation computed from them
  E  analyst estimates (opinions, labelled as such)
  N  news (untrusted third-party text)
  M  your own mandate and guardrail flags
  F  primary filings (SEC EDGAR, tier 1)
  X  market context: benchmark and macro (indices, rates, volatility, FX)

All arithmetic is done here, in code; the model only reads the results.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

from portfolio_agent.analytics.technicals import compute_technicals
from portfolio_agent.news.models import NewsBundle
from portfolio_agent.providers.base import Financials, PriceHistory, Profile
from portfolio_agent.reco.engine import Flag, PositionFacts

DISCOUNT_RATE = 0.09      # assumption for the reverse DCF, stated in the evidence text
TERMINAL_GROWTH = 0.025
DCF_YEARS = 10


@dataclass
class Evidence:
    id: str
    kind: str        # P, D, E, N, M, F
    source: str
    as_of: str       # publication / period date of the information
    text: str
    tier: int = 3    # 1 primary/official, 2 vendor/major news, 3 commentary; 0 = your own settings
    url: str = ""
    retrieved: str = ""


def _big(v: float) -> str:
    a = abs(v)
    if a >= 1e9:
        return f"{v / 1e9:,.2f}B"
    if a >= 1e6:
        return f"{v / 1e6:,.2f}M"
    return f"{v:,.2f}"


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v * 100:+.1f}%"


def _series(fin: Financials, metric: str, quarterly: bool = False) -> pd.Series:
    d = (fin.quarterly if quarterly else fin.annual).get(metric, {})
    if not d:
        return pd.Series(dtype=float)
    s = pd.Series(d, dtype=float)
    s.index = pd.to_datetime(s.index)
    return s.sort_index()


def _cagr(s: pd.Series) -> float | None:
    s = s.dropna()
    if len(s) < 2 or s.iloc[0] <= 0 or s.iloc[-1] <= 0:
        return None
    years = (s.index[-1] - s.index[0]).days / 365.25
    return (s.iloc[-1] / s.iloc[0]) ** (1 / years) - 1 if years > 0.5 else None


def implied_growth(ev: float, fcf: float, r: float = DISCOUNT_RATE, g_term: float = TERMINAL_GROWTH,
                   years: int = DCF_YEARS) -> float | None:
    """Annual FCF growth for `years` that makes a DCF equal today's enterprise value (bisection)."""
    if fcf <= 0 or ev <= 0:
        return None

    def value(g: float) -> float:
        pv, f = 0.0, fcf
        for t in range(1, years + 1):
            f *= 1 + g
            pv += f / (1 + r) ** t
        return pv + f * (1 + g_term) / (r - g_term) / (1 + r) ** years

    lo, hi = -0.5, 1.5
    if value(lo) > ev or value(hi) < ev:
        return None
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if value(mid) < ev else (lo, mid)
    return (lo + hi) / 2


def _price_at(close: pd.Series, when: pd.Timestamp) -> float | None:
    before = close[close.index <= when]
    if before.empty or (when - before.index[-1]).days > 10:
        return None
    return float(before.iloc[-1])


_DEFAULT_TIER = {"P": 2, "D": 2, "E": 2, "N": 3, "M": 0, "F": 1, "X": 2}


class _Pack:
    def __init__(self) -> None:
        self.items: list[Evidence] = []
        self._n: dict[str, int] = {}

    def add(self, kind: str, source: str, as_of: str, text: str, tier: int | None = None, url: str = "") -> None:
        self._n[kind] = self._n.get(kind, 0) + 1
        self.items.append(Evidence(f"{kind}{self._n[kind]}", kind, source, as_of, text,
                                   _DEFAULT_TIER[kind] if tier is None else tier, url))


def build_evidence(f: PositionFacts, flags: list[Flag], history: PriceHistory | None, long_history: PriceHistory | None,
                   profile: Profile | None, fin: Financials | None, news: NewsBundle | None,
                   share_weight: bool = False, publisher_tier=None,
                   mandate: list[str] | None = None) -> tuple[list[Evidence], list[str]]:
    """Return (evidence items, data limitations). Nothing about amounts or your cost basis is included."""
    pk, gaps = _Pack(), []

    # P: price behaviour (context only).
    if history is not None and not history.bars.empty:
        t = compute_technicals(history.bars)
        src, asof = f"{history.source}:{history.symbol}", f"{history.as_of:%Y-%m-%d}"
        pk.add("P", src, asof, f"Last close {t.last_close:,.2f} {history.currency or ''}; 1-day {_pct(t.change_1d)}; "
               f"3-month {_pct(t.ret_3m)}; 6-month {_pct(t.ret_6m)}; 1-year {_pct(t.ret_1y)}")
        pk.add("P", src, asof, f"52-week high {t.high_52w:,.2f}, low {t.low_52w:,.2f}; price is "
               f"{_pct(t.pct_from_52w_high)} from the high" if t.high_52w else "52-week range: too little history")
        pk.add("P", src, asof, f"Trend {t.trend}; RSI(14) {t.rsi14:.0f}" if t.rsi14 is not None else f"Trend {t.trend}")
        if history.stale:
            gaps.append("price history is a stale cached copy")
    else:
        gaps.append("no price history")

    # D: fundamentals.
    close_long = long_history.bars["close"].dropna() if long_history is not None and not long_history.bars.empty else None
    if fin is not None:
        src = f"{fin.source}:{fin.symbol} statements"
        ccy = fin.currency or (profile.currency if profile else None) or ""
        rev = _series(fin, "revenue")
        if not rev.empty:
            yrs = ", ".join(f"FY{d.year} {_big(v)}" for d, v in rev.items())
            pk.add("D", src, f"{rev.index[-1]:%Y-%m-%d}", f"Annual revenue ({ccy}): {yrs}; CAGR {_pct(_cagr(rev))} "
                   f"over {len(rev) - 1} years")
        margins = []
        for d in rev.index:
            parts = []
            for m, label in (("gross_profit", "gross"), ("operating_income", "operating"), ("net_income", "net"),
                             ("free_cash_flow", "FCF")):
                s = _series(fin, m)
                if d in s.index and rev[d]:
                    parts.append(f"{label} {s[d] / rev[d] * 100:.1f}%")
            if parts:
                margins.append(f"FY{d.year}: " + ", ".join(parts))
        if margins:
            pk.add("D", src, f"{rev.index[-1]:%Y-%m-%d}", "Margins by year: " + "; ".join(margins))
        fcf, ni = _series(fin, "free_cash_flow"), _series(fin, "net_income")
        common = fcf.index.intersection(ni.index)
        if len(common):
            conv = "; ".join(f"FY{d.year} {fcf[d] / ni[d] * 100:.0f}%" for d in common if ni[d] > 0)
            if conv:
                pk.add("D", src, f"{common[-1]:%Y-%m-%d}", f"Cash conversion (FCF / net income): {conv}")
        cash, debt, eq, oi = (_series(fin, m) for m in ("cash", "total_debt", "equity", "operating_income"))
        if not cash.empty and not debt.empty:
            d = cash.index[-1]
            net = (debt.get(d, 0.0) or 0.0) - cash[d]
            pk.add("D", src, f"{d:%Y-%m-%d}", f"Balance sheet FY{d.year}: cash and short-term investments {_big(cash[d])}, "
                   f"total debt {_big(debt.get(d, 0.0))}, net {'debt' if net > 0 else 'cash'} {_big(abs(net))} ({ccy})")
            if d in eq.index and d in oi.index:
                ic = eq[d] + debt.get(d, 0.0) - cash[d]
                if ic > 0:
                    pk.add("D", src, f"{d:%Y-%m-%d}", f"Approximate return on invested capital FY{d.year}: "
                           f"{oi[d] * 0.79 / ic * 100:.0f}% (operating income after a 21% notional tax / "
                           "(equity + debt - cash))")
        sh = _series(fin, "shares_outstanding")
        if len(sh) >= 2:
            pk.add("D", src, f"{sh.index[-1]:%Y-%m-%d}", f"Shares outstanding changed {_pct(sh.iloc[-1] / sh.iloc[0] - 1)} "
                   f"from FY{sh.index[0].year} to FY{sh.index[-1].year} (negative = buybacks, positive = dilution)")
        qrev = _series(fin, "revenue", quarterly=True)
        if len(qrev) >= 5:
            last, year_ago = qrev.index[-1], qrev.index[-5]
            pk.add("D", src, f"{last:%Y-%m-%d}", f"Latest quarter (ended {last:%Y-%m-%d}) revenue {_big(qrev[last])}, "
                   f"{_pct(qrev[last] / qrev[year_ago] - 1)} vs the same quarter a year earlier")
        elif len(qrev):
            pk.add("D", src, f"{qrev.index[-1]:%Y-%m-%d}", "Quarterly revenue: " +
                   ", ".join(f"{d:%Y-%m-%d} {_big(v)}" for d, v in qrev.items()))

        # Valuation: now and vs the company's own history, computed from statements and archived prices.
        if close_long is not None and not sh.empty and f.price is not None:
            mcap_now = f.price * sh.iloc[-1]
            hist, ps_hist = [], []
            for d in rev.index:
                p = _price_at(close_long, d)
                shares = sh.get(d)
                if p is None or shares is None or not rev[d]:
                    continue
                ps = p * shares / rev[d]
                ps_hist.append(ps)
                part = f"FY{d.year} end: P/S {ps:.1f}"
                if d in ni.index and ni[d] > 0:
                    part += f", P/E {p * shares / ni[d]:.1f}"
                hist.append(part)
            ttm_rev = qrev.iloc[-4:].sum() if len(qrev) >= 4 else rev.iloc[-1]
            qni = _series(fin, "net_income", quarterly=True)
            ttm_ni = qni.iloc[-4:].sum() if len(qni) >= 4 else (ni.iloc[-1] if not ni.empty else None)
            now_txt = f"Now (price {f.price:,.2f}, latest share count): P/S {mcap_now / ttm_rev:.1f} on trailing revenue"
            if ttm_ni and ttm_ni > 0:
                now_txt += f", P/E {mcap_now / ttm_ni:.1f} on trailing net income"
            if ps_hist:
                now_txt += f". Own history: {'; '.join(hist)}"
            pk.add("D", "computed from statements and prices", str(f.price_as_of or ""), now_txt +
                   (". Note: price and statements may be in different currencies" if ccy and f.currency and ccy != f.currency
                    else ""))
            if not fcf.empty:
                ev = mcap_now + (debt.iloc[-1] if not debt.empty else 0) - (cash.iloc[-1] if not cash.empty else 0)
                g = implied_growth(ev, fcf.iloc[-1])
                pk.add("D", "computed reverse DCF", str(f.price_as_of or ""),
                       f"Reverse DCF: today's enterprise value {_big(ev)} implies {_pct(g)} annual FCF growth for "
                       f"{DCF_YEARS} years from FY{fcf.index[-1].year} FCF {_big(fcf.iloc[-1])}, at a "
                       f"{DISCOUNT_RATE * 100:.0f}% discount rate and {TERMINAL_GROWTH * 100:.1f}% terminal growth "
                       "(assumptions, not facts)" if g is not None else
                       "Reverse DCF not meaningful (negative or zero free cash flow, or outside the solver range)")
        else:
            gaps.append("valuation history not computed (missing long price history or share count)")

        # E: analyst estimates (opinions).
        trend = fin.estimates.get("eps_trend", {})
        if trend:
            rows = []
            for period, v in trend.items():
                if "current" in v and "90daysAgo" in v:
                    rows.append(f"{period}: {v['current']:.2f} now vs {v['90daysAgo']:.2f} 90 days ago")
            if rows:
                pk.add("E", f"{fin.source}:{fin.symbol} estimates", f"{fin.fetched_at:%Y-%m-%d}",
                       "Analyst EPS estimate trend (consensus opinion): " + "; ".join(rows))
        rev_tbl = fin.estimates.get("eps_revisions", {})
        if rev_tbl:
            rows = [f"{p}: {int(v.get('upLast30days', 0))} up / {int(v.get('downLast30days', 0))} down in 30 days"
                    for p, v in rev_tbl.items()]
            pk.add("E", f"{fin.source}:{fin.symbol} estimates", f"{fin.fetched_at:%Y-%m-%d}",
                   "Analyst EPS revisions: " + "; ".join(rows))
        if not trend and not rev_tbl:
            gaps.append("analyst estimates and revisions unavailable")
        if fin.stale:
            gaps.append("financial statements are a stale cached copy")
    else:
        gaps.append("no financial statements (business quality and valuation cannot be checked from data)")

    if profile is not None:
        fu = profile.fundamentals
        bits = [f"{k} {fu[k]:.2f}" for k in ("pe_forward", "ev_ebitda", "peg") if isinstance(fu.get(k), (int, float))]
        if bits:
            pk.add("D", f"{profile.source}:{profile.symbol} profile", f"{profile.fetched_at:%Y-%m-%d}",
                   "Provider valuation snapshot: " + ", ".join(bits))
        if fu.get("analyst_target_mean"):
            pk.add("E", f"{profile.source}:{profile.symbol} profile", f"{profile.fetched_at:%Y-%m-%d}",
                   f"Mean analyst price target {fu['analyst_target_mean']:,.2f} from {fu.get('analyst_count', 'n/a')} "
                   f"analysts, consensus '{fu.get('analyst_consensus', 'n/a')}' (opinion)")
    else:
        gaps.append("no company profile (provider rate-limited or unavailable)")

    for n in (news.items if news else []):
        tier = publisher_tier(n.url) if publisher_tier else 3
        pk.items.append(Evidence(n.id, "N", n.source, f"{n.published_at:%Y-%m-%d}", n.text[:600], tier, n.url))
    if not news or not news.items:
        gaps.append("no recent company news found")

    for line in mandate or []:
        pk.add("M", "investor_profile.yaml", str(date.today()), line)
    for fl in flags:
        if fl.kind == "review":
            pk.add("M", "review flag", str(date.today()), fl.detail)
    if share_weight and f.weight is not None:
        pk.add("M", "your portfolio", str(date.today()), f"Position weight {f.weight * 100:.1f}% of invested value")
    return pk.items, gaps


def market_context(f: PositionFacts, history: PriceHistory | None, benchmark: PriceHistory | None,
                   macro: list | None, start: int = 1) -> list[Evidence]:
    """X items for the market trends analyst: the holding against its benchmark, and the macro backdrop."""
    out: list[Evidence] = []

    def add(source: str, as_of: str, text: str) -> None:
        out.append(Evidence(f"X{start + len(out)}", "X", source, as_of, text, _DEFAULT_TIER["X"]))

    if benchmark is not None and not benchmark.bars.empty:
        b = compute_technicals(benchmark.bars)
        line = (f"Benchmark {benchmark.symbol}: 3-month {_pct(b.ret_3m)}; 6-month {_pct(b.ret_6m)}; 1-year "
                f"{_pct(b.ret_1y)}; {_pct(b.pct_from_52w_high)} from its 52-week high; trend {b.trend}")
        add(f"{benchmark.source}:{benchmark.symbol}", f"{benchmark.as_of:%Y-%m-%d}", line)
        if history is not None and not history.bars.empty:
            t = compute_technicals(history.bars)
            rel = [f"{lbl} {_pct(x - y)}" for lbl, x, y in (("3-month", t.ret_3m, b.ret_3m),
                                                            ("1-year", t.ret_1y, b.ret_1y))
                   if x is not None and y is not None]
            if rel:
                add("computed", f"{history.as_of:%Y-%m-%d}",
                    f"{f.ticker} return minus {benchmark.symbol} return: " + "; ".join(rel))
    for m in macro or []:
        if m.value is None or m.as_of is None:
            continue
        chg = f", 1-day {_pct(m.change_1d)}" if m.change_1d is not None else ""
        add(m.source, f"{m.as_of:%Y-%m-%d}", f"{m.label}: {m.value:,.2f}{chg}" + (" (stale)" if m.stale else ""))
    if f.sector:
        add("provider profile", str(date.today()), f"{f.ticker} sector: {f.sector}")
    return out
