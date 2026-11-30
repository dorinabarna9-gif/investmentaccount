"""Command-line entry point: `agent ...`."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from portfolio_agent import DISCLAIMER
from portfolio_agent.config import load_config
from portfolio_agent.ingest import load_transactions
from portfolio_agent.ingest.common import ParseError
from portfolio_agent.models import Portfolio, Transaction, Warning_
from portfolio_agent.portfolio import build_portfolio, tax_flags
from portfolio_agent.portfolio.corporate_actions import corporate_action_transactions
from portfolio_agent.portfolio.ledger import apply_ticker_renames
from portfolio_agent.portfolio.tax import TAX_NOTE

app = typer.Typer(help="Advisory-only portfolio monitoring agent. It never places trades.", no_args_is_help=True)
console = Console()

ConfigOpt = Annotated[Path, typer.Option("--config", "-c", help="Path to config.yaml")]


def _fmt(v: Decimal | None, places: int = 2) -> str:
    return "n/a" if v is None else f"{v:,.{places}f}"


def _qty(v: Decimal) -> str:
    return f"{v.normalize():f}"


def _load(paths: list[str] | None, fmt: str | None, config: Path) -> Portfolio:
    cfg = load_config(config)
    sources = paths or cfg.portfolio.paths
    txs: list[Transaction] = []
    warnings: list[Warning_] = []
    for src in sources:
        try:
            res = load_transactions(src, fmt or cfg.portfolio.format, base_currency=cfg.base_currency,
                                    fx_rate_convention=cfg.revolut.fx_rate_convention)
        except FileNotFoundError:
            console.print(f"[red]File not found:[/red] {escape(src)}")
            raise typer.Exit(1) from None
        except ParseError as exc:
            console.print(f"[red]Cannot parse {escape(src)}:[/red] {escape(str(exc))}")
            raise typer.Exit(1) from None
        console.print(f"[dim]Parsed {escape(src)} as {res.detected_format}: "
                      f"{len(res.transactions)} transactions[/dim]")
        txs += res.transactions
        warnings += [w.model_copy(update={"message": f"{Path(src).name}: {w.message}"}) for w in res.warnings]
    if cfg.revolut.ticker_renames:
        txs = apply_ticker_renames(txs, cfg.revolut.ticker_renames)
    txs += corporate_action_transactions(cfg.revolut.corporate_actions, {})
    return build_portfolio(txs, cfg.base_currency, initial_warnings=warnings)


def _render(pf: Portfolio, show_lots: bool, cfg_path: Path) -> None:
    cfg = load_config(cfg_path)
    base = pf.base_currency
    t = Table(title=f"Open positions (as of last transaction {pf.as_of:%Y-%m-%d})" if pf.as_of else "Open positions")
    for col in ("Ticker", "Ccy", "Qty", "Avg cost (Revolut/WAC)", "Avg cost (FIFO)", "Cost basis",
                f"Cost basis {base}", "Realised", f"Realised {base}", "Dividends"):
        t.add_column(col, justify="right" if col not in ("Ticker", "Ccy") else "left")
    for p in pf.open_positions():
        t.add_row(p.ticker, p.currency, _qty(p.quantity), _fmt(p.avg_cost_wac_local, 4), _fmt(p.avg_cost_fifo_local, 4),
                  _fmt(p.cost_basis_local), _fmt(p.cost_basis_base), _fmt(p.realised_pnl_local),
                  _fmt(p.realised_pnl_base), _fmt(p.dividends_local))
    console.print(t)

    closed = sorted(p for p, pos in pf.positions.items() if not pos.is_open)
    if closed:
        c = Table(title="Fully closed positions")
        for col in ("Ticker", "Ccy", "Realised", f"Realised {base}", "Dividends"):
            c.add_column(col)
        for tk in closed:
            p = pf.positions[tk]
            c.add_row(tk, p.currency, _fmt(p.realised_pnl_local), _fmt(p.realised_pnl_base), _fmt(p.dividends_local))
        console.print(c)

    if show_lots:
        lt = Table(title="Open tax lots (FIFO)")
        for col in ("Ticker", "Opened", "Qty", "Cost/share", "Cost", f"Cost {base}", "Days held"):
            lt.add_column(col)
        now = datetime.now(UTC)
        for p in pf.open_positions():
            for lot in p.lots:
                lt.add_row(p.ticker, f"{lot.open_date:%Y-%m-%d}", _qty(lot.quantity), _fmt(lot.cost_per_share_local, 4),
                           _fmt(lot.cost_local), _fmt(lot.cost_base), str((now - lot.open_date).days))
        console.print(lt)

    cash = ", ".join(f"{_fmt(v)} {k}" for k, v in sorted(pf.cash.items())) or "none"
    fees = ", ".join(f"{_fmt(v)} {k}" for k, v in sorted(pf.total_fees_local.items())) or "none"
    console.print(f"[bold]Cash:[/bold] {cash}    [bold]Fees paid:[/bold] {fees}")
    console.print("[dim]Market value and unrealised P&L require market data (Phase 2).[/dim]")

    flags = tax_flags(pf, holding_thresholds_days=tuple(cfg.tax.holding_period_thresholds_days),
                      lookahead_days=cfg.tax.lookahead_days)
    if flags:
        console.print(f"\n[bold]Tax-relevant flags[/bold] [dim]({TAX_NOTE})[/dim]")
        for f in flags:
            console.print(escape(f"  • [{f.kind}] {f.ticker or ''} {f.detail}"))

    def _line(w: Warning_) -> str:
        return escape(f"  • {'row ' + str(w.source_row) + ': ' if w.source_row else ''}{w.message}")

    notes = [w for w in pf.warnings if w.info]
    warns = [w for w in pf.warnings if not w.info]
    if notes:
        console.print(f"\n[dim]{len(notes)} note(s), handled automatically:[/dim]")
        for w in notes:
            console.print(f"[dim]{_line(w)}[/dim]")
    if warns:
        console.print(f"\n[yellow]{len(warns)} warning(s):[/yellow]")
        for w in warns:
            console.print(_line(w))
    console.print(f"\n[dim italic]{DISCLAIMER}[/dim italic]")


@app.command("import")
def import_cmd(
    path: Annotated[list[str] | None, typer.Argument(
        help="One or more Revolut CSVs / holdings YAMLs (default: config portfolio.path)")] = None,
    fmt: Annotated[str | None, typer.Option("--format", "-f", help="auto | revolut | yaml")] = None,
    lots: Annotated[bool, typer.Option("--lots", help="Show individual tax lots")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the normalised portfolio as JSON")] = False,
    config: ConfigOpt = Path("config.yaml"),
) -> None:
    """Parse a statement and show positions, cost basis, realised P&L, dividends, fees and cash."""
    pf = _load(path, fmt, config)
    if as_json:
        print(json.dumps(pf.model_dump(mode="json"), indent=2, default=str))
        return
    _render(pf, lots, config)


def _not_yet(phase: int) -> None:
    console.print(f"[yellow]Not implemented yet. Arrives in Phase {phase}.[/yellow]")
    raise typer.Exit(2)


RefreshOpt = Annotated[bool, typer.Option("--refresh", help="Ignore the cache and fetch fresh data")]


def _provider(config: Path, refresh: bool):
    from datetime import timedelta

    from portfolio_agent.cache import CachedProvider, Store
    from portfolio_agent.providers import get_provider

    md = load_config(config).market_data
    return CachedProvider(get_provider(md.provider), Store(md.db_path),
                          history_ttl=timedelta(minutes=md.history_ttl_minutes),
                          profile_ttl=timedelta(hours=md.profile_ttl_hours), refresh=refresh)


@app.command()
def portfolio(config: ConfigOpt = Path("config.yaml"), refresh: RefreshOpt = False,
              no_macro: Annotated[bool, typer.Option("--no-macro", help="Skip the market snapshot")] = False) -> None:
    """Portfolio assessment with live market data: value, P&L incl. FX effect, allocation, risk."""
    from portfolio_agent.assessment import assess
    from portfolio_agent.render import render_portfolio

    cfg = load_config(config)
    pf = _load(None, None, config)
    with console.status("Fetching market data…"):
        a = assess(pf, cfg, _provider(config, refresh), include_macro=not no_macro)
    render_portfolio(console, a, cfg.risk)


@app.command()
def analyze(
    ticker: str,
    symbol: Annotated[str | None, typer.Option("--symbol", "-s", help="Provider symbol, e.g. SAP.DE")] = None,
    config: ConfigOpt = Path("config.yaml"),
    refresh: RefreshOpt = False,
) -> None:
    """Data deep-dive on a holding or any ticker: price, technicals, fundamentals, your position."""
    from portfolio_agent.analytics.technicals import compute_technicals
    from portfolio_agent.providers import DataUnavailable
    from portfolio_agent.render import render_analysis
    from portfolio_agent.symbols import resolve_symbol

    cfg = load_config(config)
    t = ticker.upper()
    provider = _provider(config, refresh)
    from portfolio_agent.assessment import repaired_history

    pos = None
    pf = None
    try:
        pf = _load(None, None, config)
        pos = pf.positions.get(t)
    except typer.Exit:
        pass  # analyzing works without a statement
    issues: list[str] = []
    if symbol:
        sym = symbol
    else:
        ccy = pos.currency if pos else "USD"
        ref = pos.lots[-1].cost_per_share_local if pos and pos.lots else None
        res = resolve_symbol(t, ccy, provider, cfg.symbols, ref)
        if res.symbol is None:
            console.print(f"[red]{escape(t)}: {escape(res.note)}[/red]")
            raise typer.Exit(1)
        sym = res.symbol
        if res.method == "auto":
            issues.append(f"Symbol auto-resolved: {res.note}")
    with console.status(f"Fetching {sym}…"):
        try:
            h = provider.history(sym, cfg.market_data.lookback_days + 10)
        except DataUnavailable as exc:
            console.print(f"[red]No price data for {escape(sym)}: {escape(str(exc))}[/red]")
            raise typer.Exit(1) from None
        if pf is not None:
            h = repaired_history(h, pf, t, issues)
        try:
            prof = provider.profile(sym)
        except DataUnavailable as exc:
            prof = None
            issues.append(f"No profile/fundamentals: {exc}")
        fx_rate = None
        if pos and pos.currency != cfg.base_currency:
            try:
                fx_rate = provider.history(f"{cfg.base_currency}{pos.currency}=X", 10).last_close
            except DataUnavailable as exc:
                issues.append(f"No FX rate: {exc}")
    render_analysis(console, t, sym, h, compute_technicals(h.bars), prof, pos, cfg.base_currency, fx_rate, issues)


@app.command()
def symbols(config: ConfigOpt = Path("config.yaml"), refresh: RefreshOpt = False) -> None:
    """Show how each holding maps to a market-data symbol, with a YAML snippet to pin them."""
    from portfolio_agent.symbols import resolve_symbol

    cfg = load_config(config)
    pf = _load(None, None, config)
    provider = _provider(config, refresh)
    t = Table(title="Symbol resolution")
    for col in ("Ticker", "Ccy", "Symbol", "Method", "Check"):
        t.add_column(col)
    pins: dict[str, str] = {}
    with console.status("Resolving…"):
        for p in pf.open_positions():
            ref = p.lots[-1].cost_per_share_local if p.lots else None
            r = resolve_symbol(p.ticker, p.currency, provider, cfg.symbols, ref)
            t.add_row(p.ticker, p.currency, r.symbol or "[red]?[/red]", r.method, escape(r.note))
            if r.symbol and r.method in ("auto", "config"):
                pins[p.ticker] = r.symbol
    console.print(t)
    if pins:
        console.print("Once checked, paste into config.yaml:\n[cyan]symbols:[/cyan]")
        for k, v in pins.items():
            console.print(f"[cyan]  {k}: {v}[/cyan]")


@app.command()
def briefing() -> None:
    """Daily Markdown briefing (Phase 5)."""
    _not_yet(5)


@app.command()
def watch() -> None:
    """Run scheduled monitoring and alerts (Phase 5)."""
    _not_yet(5)


if __name__ == "__main__":
    app()
