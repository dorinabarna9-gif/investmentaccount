"""Terminal rendering for market-data commands. Facts only: no opinions or recommendations here."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from portfolio_agent import DISCLAIMER
from portfolio_agent.analytics.technicals import Technicals
from portfolio_agent.assessment import Assessment
from portfolio_agent.models import Position
from portfolio_agent.providers.base import PriceHistory, Profile


def num(v: float | Decimal | None, places: int = 2) -> str:
    return "n/a" if v is None else f"{float(v):,.{places}f}"


def pct(v: float | Decimal | None, places: int = 1, signed: bool = True) -> str:
    if v is None:
        return "n/a"
    s = f"{float(v) * 100:+,.{places}f}%" if signed else f"{float(v) * 100:,.{places}f}%"
    return s


def colour_pct(v: float | Decimal | None, places: int = 1) -> str:
    if v is None:
        return "n/a"
    c = "green" if v > 0 else "red" if v < 0 else "white"
    return f"[{c}]{pct(v, places)}[/{c}]"


def colour_num(v: float | Decimal | None, places: int = 2) -> str:
    if v is None:
        return "n/a"
    c = "green" if v > 0 else "red" if v < 0 else "white"
    return f"[{c}]{float(v):+,.{places}f}[/{c}]"


def render_macro(console: Console, a: Assessment) -> None:
    if not a.macro:
        return
    t = Table(title="Market snapshot", title_justify="left")
    for col in ("Index", "Last", "1D", "As of", "Source"):
        t.add_column(col)
    for m in a.macro:
        t.add_row(m.label, num(m.value, 4 if "EUR/USD" in m.label else 2), colour_pct(m.change_1d, 2),
                  (f"{m.as_of:%Y-%m-%d}" if m.as_of else "n/a") + (" [yellow]STALE[/yellow]" if m.stale else ""),
                  f"{m.source}:{m.symbol}")
    console.print(t)


def render_portfolio(console: Console, a: Assessment, rules: Any) -> None:
    base = a.base_currency
    v = a.valuation
    render_macro(console, a)

    t = Table(title=f"Holdings, valued in {base}", title_justify="left")
    for col in ("Ticker", "Price", "As of", f"Value {base}", "Weight", f"Unreal. {base}", "Price ret.",
                f"FX eff. {base}", f"Total ret. {base}"):
        t.add_column(col, justify="left" if col in ("Ticker", "As of") else "right")
    for p in sorted(v.positions, key=lambda p: -(p.market_value_base or 0)):
        s = p.split
        weight = pct(p.weight, 1, signed=False)
        prof = a.profiles.get(p.ticker)
        cap = rules.max_etf_weight if prof is not None and prof.quote_type == "ETF" else rules.max_position_weight
        if p.weight is not None and cap is not None and p.weight > cap:
            weight = f"[bold red]{weight}[/bold red]"
        t.add_row(
            p.ticker,
            f"{num(p.price_local)} {p.currency}" if p.price_local is not None else "n/a",
            f"{p.price_as_of:%Y-%m-%d}" if p.price_as_of else "n/a",
            num(p.market_value_base), weight, colour_num(p.unrealised_pnl_base),
            colour_pct(s.local_return if s else None), colour_num(s.fx_effect_base if s else None),
            colour_pct(s.total_return_base if s else None),
        )
    console.print(t)

    cost = sum((p.cost_basis_base or Decimal(0)) for p in v.positions)
    console.print(
        f"[bold]Invested:[/bold] {num(v.invested_value_base)} {base}   [bold]Cash:[/bold] {num(v.cash_base)} {base}   "
        f"[bold]Total:[/bold] {num(v.total_value_base)} {base}\n"
        f"[bold]Unrealised:[/bold] {colour_num(v.unrealised_pnl_base)} {base} on cost {num(cost)}   "
        f"[bold]Realised (all time):[/bold] {colour_num(v.realised_pnl_base)}   "
        f"[bold]Dividends:[/bold] {num(v.dividends_base)} {base}"
    )
    fx_txt = ", ".join(f"{base}{c} {r:.4f} (as of {a.fx_as_of.get(c):%Y-%m-%d})" for c, r in a.fx_rates.items()
                       if a.fx_as_of.get(c))
    if fx_txt:
        console.print(f"[dim]FX used: {fx_txt}. FX effect = currency move on your original {base} cost.[/dim]")

    # Allocation
    at = Table(title="Allocation (share of invested value)", title_justify="left")
    at.add_column("Sector / type")
    at.add_column("Wt", justify="right")
    at.add_column("Country")
    at.add_column("Wt", justify="right")
    at.add_column("Currency")
    at.add_column("Wt", justify="right")
    cols = [list(a.allocation["sector"].items()), list(a.allocation["country"].items()),
            list(a.allocation["currency"].items())]
    for i in range(max(len(c) for c in cols)):
        row: list[str] = []
        for c, limit in zip(cols, (rules.max_sector_weight, None, rules.max_currency_weight), strict=True):
            if i < len(c):
                label, w = c[i]
                ws = pct(w, 1, signed=False)
                if limit is not None and w > limit and not label.startswith(("ETF", "Unknown")):
                    ws = f"[bold red]{ws}[/bold red]"
                row += [escape(label), ws]
            else:
                row += ["", ""]
        t_row = row
        at.add_row(*t_row)
    console.print(at)
    c = a.concentration
    console.print(f"Concentration: largest {pct(c['top1'], 1, False)}, top 3 {pct(c['top3'], 1, False)}, "
                  f"effective number of holdings {c['effective_n']:.1f} (HHI {c['hhi']:.3f}). "
                  "[dim]Red = above your config limit (risk rules are evaluated fully in Phase 4).[/dim]")

    # Risk
    r = a.risk
    if r:
        rt = Table(title=f"Risk & performance ({base})", title_justify="left",
                   caption=f"Current holdings simulated {r.start:%Y-%m-%d} → {r.end:%Y-%m-%d}, "
                           f"{r.observations} trading days", caption_justify="left")
        rt.add_column("Metric")
        rt.add_column("Portfolio", justify="right")
        rt.add_column(f"Benchmark {a.benchmark} ({base})", justify="right")
        for k in ("1M", "3M", "6M", "YTD", "1Y"):
            rt.add_row(f"Return {k}", colour_pct(r.returns.get(k)), colour_pct(r.benchmark_returns.get(k)))
        rt.add_row("Volatility (ann.)", pct(r.volatility_ann, 1, False), "")
        rt.add_row("Max drawdown", pct(r.max_drawdown), "")
        rt.add_row(f"Sharpe (rf {pct(r.risk_free_rate, 1, False)})", num(r.sharpe), "")
        rt.add_row("Beta", num(r.beta), "1.00")
        rt.add_row("Correlation", num(r.correlation_to_benchmark), "")
        console.print(rt)
        console.print("[dim]Simulated: today's share counts priced over the window. It describes the risk you "
                      "hold now, not your actual track record.[/dim]")
        if a.correlations:
            console.print("Most correlated pairs: " + ", ".join(f"{x}/{y} {c:.2f}" for x, y, c in a.correlations))

    render_footer(console, a)


def render_footer(console: Console, a: Assessment) -> None:
    auto = [r for r in a.resolutions.values() if r.method == "auto"]
    if auto:
        console.print("\n[cyan]Auto-resolved symbols. Confirm, then pin them under `symbols:` in config.yaml:[/cyan]")
        for r in auto:
            console.print(escape(f"  • {r.ticker} → {r.symbol}: {r.note}"))
    if a.issues:
        console.print(f"\n[yellow]Data issues ({len(a.issues)}):[/yellow]")
        for i in a.issues:
            console.print(escape(f"  • {i}"))
    console.print(f"\n[dim]Generated {a.generated_at:%Y-%m-%d %H:%M} UTC. Sources: "
                  f"{escape(', '.join(sorted(a.sources))) or 'none'}[/dim]")
    console.print(f"[dim italic]{DISCLAIMER}[/dim italic]")


_FUND_LABELS: list[tuple[str, str, str]] = [  # key, label, format
    ("market_cap", "Market cap", "big"), ("pe_trailing", "P/E (trailing)", "x"), ("pe_forward", "P/E (forward)", "x"),
    ("ps_ttm", "P/S (TTM)", "x"), ("pb", "P/B", "x"), ("ev_ebitda", "EV/EBITDA", "x"),
    ("revenue_growth_yoy", "Revenue growth (YoY)", "pct"), ("earnings_growth_yoy", "Earnings growth (YoY)", "pct"),
    ("gross_margin", "Gross margin", "pct"), ("operating_margin", "Operating margin", "pct"),
    ("net_margin", "Net margin", "pct"), ("roe", "Return on equity", "pct"),
    ("debt_to_equity_pct", "Debt / equity", "pctraw"), ("free_cash_flow", "Free cash flow", "big"),
    ("total_cash", "Cash", "big"), ("total_debt", "Debt", "big"), ("beta", "Beta (provider)", "x"),
    ("dividend_yield_pct", "Dividend yield", "pctraw"), ("expense_ratio", "Expense ratio", "pctraw"),
    ("fund_aum", "Fund AUM", "big"), ("next_earnings", "Next earnings", "str"),
    ("last_earnings", "Last earnings (next not yet scheduled)", "str"),
    ("analyst_consensus", "Analyst consensus", "str"), ("analyst_count", "Analysts", "str"),
    ("analyst_target_mean", "Mean target price", "x"),
]


def _fmt_fund(v: Any, kind: str) -> str:
    if v is None:
        return "n/a"
    if kind == "big":
        f = float(v)
        for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
            if abs(f) >= div:
                return f"{f / div:,.2f}{suf}"
        return f"{f:,.0f}"
    if kind == "pct":
        return pct(v)
    if kind == "pctraw":  # provider already gives a percentage number
        return f"{float(v):,.2f}%"
    if kind == "x":
        return f"{float(v):,.2f}"
    return str(v)


def render_analysis(console: Console, ticker: str, symbol: str, h: PriceHistory, tech: Technicals,
                    prof: Profile | None, pos: Position | None, base: str, fx_rate: float | None,
                    issues: list[str]) -> None:
    title = f"{ticker} ({symbol})" + (f": {prof.name}" if prof and prof.name else "")
    console.print(f"[bold]{escape(title)}[/bold]")
    if prof:
        bits = [prof.quote_type, prof.sector, prof.industry, prof.country, prof.exchange, prof.category]
        console.print("[dim]" + escape(" · ".join(b for b in bits if b)) + "[/dim]")

    t = Table(title="Price & technicals", title_justify="left",
              caption=f"{h.source}, as of {h.as_of:%Y-%m-%d}{', STALE' if h.stale else ''}", caption_justify="left")
    t.add_column("Metric")
    t.add_column("Value", justify="right")
    ccy = h.currency or ""
    rows = [
        ("Last close", f"{num(tech.last_close)} {ccy}"), ("1D change", colour_pct(tech.change_1d, 2)),
        ("Trend", tech.trend), ("SMA 20 / 50 / 200", f"{num(tech.sma20)} / {num(tech.sma50)} / {num(tech.sma200)}"),
        ("RSI(14)", num(tech.rsi14, 1)),
        ("52w high / low", f"{num(tech.high_52w)} / {num(tech.low_52w)}"),
        ("From 52w high / low", f"{pct(tech.pct_from_52w_high)} / {pct(tech.pct_from_52w_low)}"),
        ("Volume vs 20d avg", f"{tech.volume_vs_20d:.2f}×" if tech.volume_vs_20d else "n/a"),
        ("Volatility (1y, ann.)", pct(tech.volatility_ann, 1, False)),
        ("Return 1M / 3M / 6M", f"{colour_pct(tech.ret_1m)} / {colour_pct(tech.ret_3m)} / {colour_pct(tech.ret_6m)}"),
        ("Return YTD / 1Y", f"{colour_pct(tech.ret_ytd)} / {colour_pct(tech.ret_1y)}"),
    ]
    for k, val in rows:
        t.add_row(k, val)
    console.print(t)

    if prof:
        ft = Table(title="Fundamentals", title_justify="left",
                   caption=f"{prof.source}, fetched {prof.fetched_at:%Y-%m-%d %H:%M} UTC"
                           f"{', STALE' if prof.stale else ''}", caption_justify="left")
        ft.add_column("Metric")
        ft.add_column("Value", justify="right")
        shown = 0
        for key, label, kind in _FUND_LABELS:
            if key in prof.fundamentals:
                ft.add_row(label, _fmt_fund(prof.fundamentals[key], kind))
                shown += 1
        if shown:
            console.print(ft)
            missing = [label for key, label, _ in _FUND_LABELS[:14] if key not in prof.fundamentals]
            if missing and prof.quote_type != "ETF":
                console.print(f"[dim]Not provided by source: {', '.join(missing)}[/dim]")
        else:
            console.print("[dim]No fundamentals provided by the source for this symbol.[/dim]")

    if pos and pos.is_open:
        mv_local = float(pos.quantity) * tech.last_close
        cost = float(pos.cost_basis_local)
        line = (f"[bold]Your position:[/bold] {pos.quantity.normalize():f} sh, cost {num(cost)} {pos.currency} "
                f"(avg {num(pos.avg_cost_fifo_local, 4)}), value {num(mv_local)} {pos.currency} "
                f"({colour_pct(mv_local / cost - 1 if cost else None)})")
        if fx_rate and pos.cost_basis_base:
            mv_base = mv_local / fx_rate
            line += f", {num(mv_base)} {base} vs cost {num(pos.cost_basis_base)} {base} " \
                    f"({colour_pct(mv_base / float(pos.cost_basis_base) - 1)})"
        console.print(line)
    for i in issues:
        console.print(f"[yellow]• {escape(i)}[/yellow]")
    console.print("[dim]Data only. Analysis and recommendations come in Phases 3–4.[/dim]")
    console.print(f"[dim italic]{DISCLAIMER}[/dim italic]")


_SENTIMENT_STYLE = {"positive": "green", "negative": "red", "mixed": "yellow", "neutral": "white",
                    "insufficient_data": "dim"}


def render_news(console: Console, bundle, summary=None) -> None:
    """Facts first (the filtered items with source, date and link), then the model's opinion, clearly labelled."""
    title = f"{bundle.ticker}" + (f": {bundle.company}" if bundle.company else "")
    console.print(f"[bold]{escape(title)}[/bold]  [dim]{len(bundle.items)} relevant of {bundle.fetched} fetched "
                  f"({bundle.dropped_irrelevant} off-topic, {bundle.dropped_duplicates} duplicates)[/dim]")
    if bundle.items:
        t = Table(show_header=True, header_style="bold", expand=False)
        for col in ("ID", "Published (UTC)", "Source", "Headline"):
            t.add_column(col, overflow="fold", max_width=90 if col == "Headline" else None)
        for it in bundle.items:
            t.add_row(it.id, f"{it.published_at:%Y-%m-%d %H:%M}", escape(it.source), escape(it.headline))
        console.print(t)
    for i in bundle.issues:
        console.print(f"[yellow]• {escape(i)}[/yellow]")
    if summary is not None:
        style = _SENTIMENT_STYLE.get(summary.sentiment, "white")
        console.print(f"\n[bold]Assessment (model opinion, {escape(summary.model)})[/bold]  "
                      f"tone: [{style}]{summary.sentiment}[/{style}]")
        for p in summary.points:
            console.print(escape(f"  • {p.text} [{', '.join(p.cites)}]"))
        if summary.watch_items:
            console.print("  [bold]Watch:[/bold]")
            for p in summary.watch_items:
                console.print(escape(f"  • {p.text} [{', '.join(p.cites)}]"))
        if not summary.points and not summary.watch_items:
            console.print("  [dim]Not enough relevant news to summarise.[/dim]")
        if summary.dropped_points:
            console.print(f"  [yellow]{len(summary.dropped_points)} point(s) rejected: cited numbers or ids "
                          f"were not in the sources.[/yellow]")
        console.print("[dim]Sources:[/dim]")
        for it in bundle.items:
            if any(it.id in p.cites for p in [*summary.points, *summary.watch_items]):
                console.print(escape(f"  [{it.id}] {it.source}, {it.published_at:%Y-%m-%d}: {it.url}"), style="dim")
    console.print()


_ACTION_STYLE = {"Buy more": "green", "Hold": "white", "Trim": "yellow", "Sell": "red", "No call": "dim"}
_SEV_STYLE = {"alert": "red", "review": "yellow", "info": "dim"}


def render_recommendation(console: Console, rec) -> None:
    """Rule flags and evidence first; the action and the model's reasoning labelled as opinion."""
    style = _ACTION_STYLE.get(rec.action, "white")
    console.print(f"[bold]{escape(rec.ticker)}[/bold] {escape(rec.name or '')}  →  [{style} bold]{rec.action}[/{style} bold]"
                  f"  [dim](confidence: {rec.confidence}; {'model ' + escape(rec.model or '') if rec.source == 'model' else 'rules only'})[/dim]")
    if rec.price is not None:
        asof = f" as of {rec.price_as_of:%Y-%m-%d}" if rec.price_as_of else ""
        w = f", weight {rec.weight * 100:.1f}%" if rec.weight is not None else ""
        console.print(f"[dim]Price {rec.price:,.2f}{asof}{w}[/dim]")
    for fl in rec.flags:
        s = _SEV_STYLE.get(fl.severity, "white")
        console.print(f"  [{s}]• [{fl.severity}] {escape(fl.text)}[/{s}]")
    if rec.rationale:
        label = "Reasoning (model opinion)" if rec.source == "model" else "Why (from your risk rules)"
        console.print(f"  [bold]{label}[/bold]")
        for p in rec.rationale:
            cites = f" [{', '.join(p.cites)}]" if p.cites else ""
            console.print(escape(f"    - {p.text}{cites}"))
    if rec.risks:
        console.print("  [bold]Risks[/bold]")
        for p in rec.risks:
            console.print(escape(f"    - {p.text} [{', '.join(p.cites)}]"))
    if rec.would_change_if:
        console.print(escape(f"  Would change if: {rec.would_change_if}"))
    for n in rec.notes:
        console.print(f"  [yellow]{escape(n)}[/yellow]")
    cited = {c for p in [*rec.rationale, *rec.risks] for c in p.cites}
    if cited:
        console.print("  [dim]Evidence cited:[/dim]")
        for e in rec.evidence:
            if e["id"] in cited:
                console.print(escape(f"    [{e['id']}] {e['text']}"), style="dim")
    console.print()
