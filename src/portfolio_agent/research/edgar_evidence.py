"""Turn EDGAR data into tier-1 evidence items (F1, F2, ...) for the thesis review."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta

from portfolio_agent.reco.evidence import Evidence, _big, _pct
from portfolio_agent.research.edgar import (
    ITEMS_8K,
    READ_8K,
    Edgar,
    Fact,
    Filing,
    InsiderTrade,
    XbrlFacts,
    section,
)
from portfolio_agent.research.http import SourceUnavailable


class _F:
    def __init__(self) -> None:
        self.items: list[Evidence] = []
        self.retrieved = datetime.now(UTC).strftime("%Y-%m-%d")

    def add(self, source: str, as_of: str, text: str, url: str = "") -> None:
        self.items.append(Evidence(f"F{len(self.items) + 1}", "F", source, as_of, text, 1, url, self.retrieved))


def _series_text(facts: list[Fact], fy: bool = True) -> str:
    return ", ".join(f"{'FY ending ' if fy else 'quarter ending '}{x.end} {_big(x.value)}" for x in facts)


def _same_quarter_last_year(series: list[Fact], f: Fact) -> Fact | None:
    for x in series:
        if abs((f.end - x.end).days - 364) <= 20:
            return x
    return None


def facts_evidence(pk: _F, fx: XbrlFacts, entity: str) -> None:
    src = f"SEC XBRL ({entity})"
    a = fx.annual
    if a.get("revenue"):
        rev = a["revenue"][-5:]
        last = rev[-1]
        pk.add(src, last.filed.isoformat(), f"Annual revenue (USD, from 10-K filings): {_series_text(rev)}; latest "
               f"filed {last.filed} (accession {last.accession})")
        parts = []
        for r in rev[-4:]:
            bits = []
            for m, label in (("gross_profit", "gross"), ("operating_income", "operating"), ("net_income", "net")):
                v = {x.end: x.value for x in a.get(m, [])}.get(r.end)
                if v is not None and r.value:
                    bits.append(f"{label} margin {v / r.value * 100:.1f}%")
            ocf = {x.end: x.value for x in a.get("operating_cash_flow", [])}.get(r.end)
            capex = {x.end: x.value for x in a.get("capex", [])}.get(r.end)
            if ocf is not None and capex is not None and r.value:
                bits.append(f"free cash flow {_big(ocf - capex)} ({(ocf - capex) / r.value * 100:.1f}% of revenue)")
            if bits:
                parts.append(f"FY ending {r.end}: " + ", ".join(bits))
        if parts:
            pk.add(src, last.filed.isoformat(), "From 10-K filings: " + "; ".join(parts))
    q = fx.quarterly.get("revenue", [])
    if q:
        last = q[-1]
        prior = _same_quarter_last_year(q, last)
        txt = f"Latest quarter in filings (ended {last.end}, {last.form} filed {last.filed}): revenue {_big(last.value)}"
        if prior:
            txt += f", {_pct(last.value / prior.value - 1)} vs the quarter ended {prior.end} ({_big(prior.value)})"
        ni = {x.end: x.value for x in fx.quarterly.get("net_income", [])}.get(last.end)
        oi = {x.end: x.value for x in fx.quarterly.get("operating_income", [])}.get(last.end)
        if oi is not None and last.value:
            txt += f"; operating margin {oi / last.value * 100:.1f}%"
        if ni is not None:
            txt += f"; net income {_big(ni)}"
        pk.add(src, last.filed.isoformat(), txt)
    inst = fx.instant
    if inst.get("cash"):
        c = inst["cash"][-1]
        sti = {x.end: x.value for x in inst.get("short_term_investments", [])}.get(c.end, 0.0)
        debt = {x.end: x.value for x in inst.get("total_debt", [])}.get(c.end)
        eq = {x.end: x.value for x in inst.get("equity", [])}.get(c.end)
        txt = f"Balance sheet at {c.end} ({c.form} filed {c.filed}): cash {_big(c.value)}"
        sti_f = {x.end: x for x in inst.get("short_term_investments", [])}.get(c.end)
        debt_f = {x.end: x for x in inst.get("total_debt", [])}.get(c.end)
        if sti:
            txt += f", marketable securities {_big(sti)} (XBRL {sti_f.concept})"
        if debt is not None:
            net = c.value + sti - debt
            txt += (f", debt {_big(debt)} (XBRL {debt_f.concept}), net {'cash' if net >= 0 else 'debt'} "
                    f"{_big(abs(net))}")
        if eq is not None:
            txt += f", shareholders' equity {_big(eq)}"
        pk.add(src, c.filed.isoformat(), txt)
    # Share counts are not split-adjusted across filings; the comparatives inside one 10-K are, so use only those.
    sh_all = a.get("diluted_shares", [])
    sh = [x for x in sh_all if sh_all and x.accession == sh_all[-1].accession]
    if len(sh) >= 2:
        pk.add(src, sh[-1].filed.isoformat(), f"Diluted share count in the latest 10-K: {_big(sh[0].value)} (FY ending "
               f"{sh[0].end}) to {_big(sh[-1].value)} (FY ending {sh[-1].end}), {_pct(sh[-1].value / sh[0].value - 1)}")
    bb, sbc = a.get("buybacks", []), a.get("stock_comp", [])
    if bb and sbc and bb[-1].end == sbc[-1].end:
        pk.add(src, bb[-1].filed.isoformat(), f"FY ending {bb[-1].end}: buybacks {_big(bb[-1].value)} vs stock-based "
               f"compensation {_big(sbc[-1].value)}")


def filings_evidence(pk: _F, ed: Edgar, filings: list[Filing], since: date, latest_fact_end: date | None,
                     gaps: list[str], read_docs: bool = True, max_docs: int = 6) -> None:
    periodic = [f for f in filings if f.form in ("10-K", "10-Q", "20-F")][:3]
    eightk = [f for f in filings if f.form == "8-K" and f.filed >= since]
    if periodic:
        pk.add("SEC EDGAR filing index", periodic[0].filed.isoformat(), "Latest periodic reports: " + "; ".join(
            f"{f.form} for period ending {f.report_date} filed {f.filed}" for f in periodic), periodic[0].url)
    if eightk:
        pk.add("SEC EDGAR filing index", eightk[0].filed.isoformat(), f"8-K current reports since {since}: " + "; ".join(
            f"{f.filed} items {', '.join(f'{i} ({ITEMS_8K.get(i, i)})' for i in f.items if i != '9.01')}"
            for f in eightk))
    docs = 0
    for f in eightk:
        if docs >= max_docs or not read_docs:
            break
        wanted = [i for i in f.items if i in READ_8K]
        try:
            if wanted:
                text = ed.document_text(f)
                for item in wanted:
                    excerpt = section(text, rf"Item\s*{re.escape(item)}", 1500) or text[:1500]
                    pk.add(f"SEC 8-K filed {f.filed}", f.filed.isoformat(),
                           f"8-K item {item} ({ITEMS_8K.get(item, item)}), text excerpt: {excerpt}", f.url)
                docs += 1
            elif "2.02" in f.items and (latest_fact_end is None or (f.report_date and f.report_date > latest_fact_end)):
                ex = ed.exhibit_text(f, "ex99")
                if ex:
                    pk.add(f"SEC 8-K exhibit 99 (earnings release) filed {f.filed}", f.filed.isoformat(),
                           f"Company earnings release (company's own figures, not yet in a 10-Q/10-K): {ex[0][:2500]}",
                           ex[1])
                    docs += 1
        except SourceUnavailable as exc:
            gaps.append(f"could not read 8-K filed {f.filed}: {exc}")


def insider_evidence(pk: _F, trades: list[InsiderTrade], today: date, gaps: list[str]) -> None:
    def summary(days: int) -> str:
        cut = today - timedelta(days=days)
        win = [t for t in trades if t.day >= cut]
        buys = [t for t in win if t.code == "P"]
        sells = [t for t in win if t.code == "S"]
        planned = [t for t in sells if t.planned]
        return (f"last {days} days: {len(buys)} open-market purchases ({_big(sum(t.value for t in buys))} USD), "
                f"{len(sells)} open-market sales ({_big(sum(t.value for t in sells))} USD), of which "
                f"{len(planned)} under pre-arranged Rule 10b5-1 plans ({_big(sum(t.value for t in planned))} USD)")

    if not trades:
        pk.add("SEC Form 4 filings", today.isoformat(), "No open-market insider purchases or sales in the Form 4 "
               "filings read (grants, option exercises and tax withholding are excluded)")
        return
    top: dict[str, float] = {}
    roles: dict[str, str] = {}
    for t in trades:
        if t.code == "S" and not t.planned and t.day >= today - timedelta(days=365):
            top[t.owner] = top.get(t.owner, 0.0) + t.value
            roles[t.owner] = t.role
    txt = "Insider trading from Form 4 filings: " + summary(90) + "; " + summary(365)
    if top:
        txt += ". Largest discretionary (non-plan) sellers, 12 months: " + ", ".join(
            f"{o} ({roles[o] or 'insider'}) {_big(v)} USD" for o, v in sorted(top.items(), key=lambda kv: -kv[1])[:3])
    pk.add("SEC Form 4 filings", max(t.day for t in trades).isoformat(), txt)


def edgar_evidence(ed: Edgar, ticker: str, today: date | None = None, read_docs: bool = True,
                   max_form4: int = 40) -> tuple[list[Evidence], list[str]]:
    today = today or datetime.now(UTC).date()
    pk, gaps = _F(), []
    try:
        cik = ed.cik(ticker)
        filings = ed.filings(cik)
    except SourceUnavailable as exc:
        return [], [f"SEC EDGAR: {exc}"]
    latest_end = None
    try:
        fx = ed.facts(cik)
        facts_evidence(pk, fx, fx.entity or ticker)
        q = fx.quarterly.get("revenue", [])
        latest_end = q[-1].end if q else None
    except SourceUnavailable as exc:
        gaps.append(f"SEC XBRL facts unavailable: {exc}")
    filings_evidence(pk, ed, filings, today - timedelta(days=120), latest_end, gaps, read_docs)
    try:
        trades = ed.insider_trades(filings, today - timedelta(days=365), max_form4)
        insider_evidence(pk, trades, today, gaps)
    except SourceUnavailable as exc:
        gaps.append(f"Form 4 insider data unavailable: {exc}")
    return pk.items, gaps



