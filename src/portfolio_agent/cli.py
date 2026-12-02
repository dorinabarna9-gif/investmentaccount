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
from portfolio_agent.ingest.common import ParseError
from portfolio_agent.models import Portfolio, Warning_
from portfolio_agent.portfolio import tax_flags
from portfolio_agent.portfolio.tax import TAX_NOTE

app = typer.Typer(help="Advisory-only portfolio monitoring agent. It never places trades.", no_args_is_help=True)
console = Console()

ConfigOpt = Annotated[Path, typer.Option("--config", "-c", help="Path to config.yaml")]


def _fmt(v: Decimal | None, places: int = 2) -> str:
    return "n/a" if v is None else f"{v:,.{places}f}"


def _qty(v: Decimal) -> str:
    return f"{v.normalize():f}"


def _load(paths: list[str] | None, fmt: str | None, config: Path) -> Portfolio:
    from portfolio_agent.services.context import load_portfolio

    cfg = load_config(config)
    log: list[str] = []
    try:
        pf = load_portfolio(cfg, paths, fmt, log)
    except FileNotFoundError as exc:
        console.print(f"[red]File not found:[/red] {escape(str(exc.filename or exc))}")
        raise typer.Exit(1) from None
    except ParseError as exc:
        console.print(f"[red]Cannot parse statement:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None
    for line in log:
        console.print(f"[dim]{escape(line)}[/dim]")
    return pf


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


def _news_service(cfg, config: Path, refresh: bool):
    from datetime import timedelta

    from portfolio_agent.cache import Store
    from portfolio_agent.config import Secrets
    from portfolio_agent.news import NewsService
    from portfolio_agent.news.providers import FinnhubNews, RssNews

    providers: list = []
    key = Secrets().finnhub_api_key
    if cfg.news.use_finnhub:
        if key:
            providers.append(FinnhubNews(key.get_secret_value()))
        else:
            console.print("[yellow]No FINNHUB_API_KEY in .env: Finnhub news skipped (RSS only).[/yellow]")
    providers += [RssNews(n, u) for n, u in {**cfg.news.rss_per_ticker, **cfg.news.rss_general}.items()]
    return NewsService(providers, Store(cfg.market_data.db_path),
                       ttl=timedelta(minutes=cfg.news.cache_ttl_minutes), refresh=refresh)


@app.command()
def news(
    ticker: Annotated[str | None, typer.Argument(help="Ticker (default: every open position)")] = None,
    summary: Annotated[bool, typer.Option("--summary", help="Summarise with Claude (needs ANTHROPIC_API_KEY)")] = False,
    days: Annotated[int | None, typer.Option("--days", help="Look-back window in days")] = None,
    config: ConfigOpt = Path("config.yaml"),
    refresh: RefreshOpt = False,
) -> None:
    """Relevant, deduplicated news per holding, optionally summarised by Claude with citations."""
    from portfolio_agent.config import Secrets
    from portfolio_agent.llm import AnthropicLLM, LLMError
    from portfolio_agent.llm.summarize import summarize_news
    from portfolio_agent.render import render_news
    from portfolio_agent.symbols import resolve_symbol

    cfg = load_config(config)
    pf = None
    try:
        pf = _load(None, None, config)
    except typer.Exit:
        pass
    if ticker:
        names = [ticker.upper()]
    elif pf:
        names = [p.ticker for p in pf.open_positions()]
    else:
        console.print("[red]Give a ticker, or provide a statement so I know your holdings.[/red]")
        raise typer.Exit(1)

    llm = None
    if summary:
        key = Secrets().anthropic_api_key
        if not key:
            console.print("[red]--summary needs ANTHROPIC_API_KEY (add it to .env or the environment).[/red] "
                          "Showing the filtered news without a summary.")
        else:
            llm = AnthropicLLM(key.get_secret_value(), cfg.llm.summary_model, cfg.llm.max_tokens)

    provider = _provider(config, refresh)
    service = _news_service(cfg, config, refresh)
    tokens_in = tokens_out = 0
    for t in names:
        pos = pf.positions.get(t) if pf else None
        res = resolve_symbol(t, pos.currency if pos else "USD", provider, cfg.symbols,
                             pos.lots[-1].cost_per_share_local if pos and pos.lots else None)
        if res.symbol is None:
            console.print(f"[yellow]{escape(t)}: {escape(res.note)}[/yellow]")
            continue
        prof = None
        try:
            prof = provider.profile(res.symbol)
        except Exception as exc:
            console.print(f"[dim]{escape(t)}: no company profile ({escape(str(exc)[:80])})[/dim]")
        if prof and prof.quote_type == "ETF":
            console.print(f"[bold]{escape(t)}[/bold] is an ETF ({escape(prof.name or '')}): company news doesn't "
                          "apply. Market-wide news comes with the daily briefing.\n")
            continue
        with console.status(f"News for {t}…"):
            bundle = service.collect(t, res.symbol.replace("-", "."), prof.name if prof else None,
                                     days or cfg.news.lookback_days, cfg.news.max_items_per_ticker)
        result = None
        if llm and bundle.items:
            with console.status(f"Summarising {t} with {llm.model}…"):
                try:
                    result = summarize_news(llm, bundle)
                    tokens_in += result.input_tokens
                    tokens_out += result.output_tokens
                except LLMError as exc:
                    console.print(f"[red]{escape(t)}: summary failed: {escape(str(exc))}[/red]")
        render_news(console, bundle, result)
    if tokens_in:
        console.print(f"[dim]Claude usage: {tokens_in:,} input + {tokens_out:,} output tokens ({cfg.llm.summary_model}).[/dim]")
    console.print(f"[dim italic]{DISCLAIMER}[/dim italic]")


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
def risk(config: ConfigOpt = Path("config.yaml"), refresh: RefreshOpt = False) -> None:
    """Profile check: target progress, risk fit, historical stress vs your drawdown limit, review flags."""
    from portfolio_agent.assessment import assess
    from portfolio_agent.risk_review import build_risk_review

    cfg = load_config(config)
    pf = _load(None, None, config)
    provider = _provider(config, refresh)
    with console.status("Fetching market data and replaying past sell-offs…"):
        a = assess(pf, cfg, provider, include_macro=False)
        rr = build_risk_review(pf, cfg, provider, a)
    style = {"ok": "green", "info": "white", "review": "yellow", "warning": "bold red"}

    def show(title: str, findings) -> None:
        if not findings:
            return
        console.print(f"[bold]{title}[/bold]")
        for f in findings:
            console.print(escape(f"  • {f.text}"), style=style[f.level])
        console.print()

    console.print(escape(" | ".join(cfg.profile.summary_lines())), style="dim")
    console.print()
    show("Progress against your target (aspiration, not a goal to chase)", rr.progress)
    show("Is the risk right for the target?", rr.fit)
    show("Plausible downside vs your drawdown tolerance", rr.downside)
    show("Concentration and size: reviews, not trades", rr.flags or [])
    show("Does your profile agree with itself?", rr.consistency)
    for i in [*a.issues, *rr.issues]:
        console.print(f"[yellow]• {escape(i)}[/yellow]")
    console.print(f"[dim italic]{DISCLAIMER}[/dim italic]")


@app.command()
def alerts(
    summary: Annotated[bool, typer.Option("--assess", help="Explain each drop with Claude (needs ANTHROPIC_API_KEY)")] = False,
    config: ConfigOpt = Path("config.yaml"),
    refresh: RefreshOpt = False,
) -> None:
    """Sharp-drop alerts for holdings: what happened, business vs sentiment, valuation, options. You decide."""
    from portfolio_agent.alerts import build_alert, detect_drops, render_alert_text
    from portfolio_agent.assessment import assess
    from portfolio_agent.config import Secrets
    from portfolio_agent.llm import AnthropicLLM

    cfg = load_config(config)
    pf = _load(None, None, config)
    provider = _provider(config, refresh)
    with console.status("Fetching market data…"):
        a = assess(pf, cfg, provider, include_macro=False)
    events = detect_drops(a.histories, cfg.risk)
    if not events:
        console.print("No sharp drops in your holdings. No action needed.")
        return
    llm = None
    if summary:
        key = Secrets().anthropic_api_key
        if key:
            llm = AnthropicLLM(key.get_secret_value(), cfg.llm.summary_model, cfg.llm.max_tokens)
        else:
            console.print("[yellow]--assess needs ANTHROPIC_API_KEY: showing facts only.[/yellow]")
    service = _news_service(cfg, config, refresh) if summary else None
    for e in events:
        prof = a.profiles.get(e.ticker)
        bundle = None
        res = a.resolutions.get(e.ticker)
        if service and res and res.symbol:
            bundle = service.collect(e.ticker, res.symbol.replace("-", "."), prof.name if prof else None,
                                     cfg.news.lookback_days, cfg.news.max_items_per_ticker)
        alert = build_alert(llm, e, bundle, prof, cfg.profile)
        console.print(escape(render_alert_text(alert)))
        console.print()


@app.command()
def backup(
    keep: Annotated[int, typer.Option(help="How many nightly backups to keep")] = 14,
    dest: Annotated[Path, typer.Option(help="Backup folder")] = Path("data/backups"),
    config: ConfigOpt = Path("config.yaml"),
) -> None:
    """Snapshot the database (safe while the app runs), statements, config and profile. Never copies .env."""
    import shutil
    import sqlite3

    from portfolio_agent.services.context import profile_path

    cfg = load_config(config)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    folder = dest / stamp
    folder.mkdir(parents=True, exist_ok=False)
    db = Path(cfg.market_data.db_path)
    if db.exists():
        with sqlite3.connect(db) as src, sqlite3.connect(folder / db.name) as out:
            src.backup(out)
    for f in [*cfg.portfolio.paths, str(config), str(profile_path(config))]:
        if Path(f).exists():
            shutil.copy2(f, folder / Path(f).name)
    olds = sorted(p for p in dest.iterdir() if p.is_dir())
    for old in olds[:-keep] if keep > 0 else []:
        shutil.rmtree(old)
    console.print(f"Backup written to {escape(str(folder))} ({len(list(folder.iterdir()))} files); kept {min(len(olds), keep)}.")


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Interface to listen on. Keep 127.0.0.1 unless behind Tailscale/VPN")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Web UI port")] = 8501,
    api_port: Annotated[int, typer.Option(help="API port (always bound to 127.0.0.1)")] = 8765,
) -> None:
    """Run the web app: FastAPI on 127.0.0.1 plus the Streamlit UI. Needs APP_PASSWORD."""
    import os
    import subprocess
    import sys
    import time

    from dotenv import load_dotenv

    load_dotenv(".env", override=False)  # keys stay in the environment; nothing is written anywhere
    if not os.environ.get("APP_PASSWORD"):
        console.print("[red]Set APP_PASSWORD (environment or .env) first: the app holds your portfolio data.[/red]")
        raise typer.Exit(1)
    if not os.environ.get("APP_SECRET"):
        console.print("[yellow]No APP_SECRET: you'll be signed out whenever the server restarts.[/yellow]")
    if host not in ("127.0.0.1", "localhost"):
        console.print(f"[yellow]Listening on {escape(host)}: only do this on a private network (e.g. Tailscale).[/yellow]")
    env = {**os.environ, "AGENT_API_URL": f"http://127.0.0.1:{api_port}"}
    app_file = Path(__file__).parent / "web" / "app.py"
    procs = [
        subprocess.Popen([sys.executable, "-m", "uvicorn", "portfolio_agent.api.main:app", "--host", "127.0.0.1",
                          "--port", str(api_port), "--log-level", "warning"], env=env),
        subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(app_file), "--server.address", host,
                          "--server.port", str(port), "--server.headless", "true",
                          "--browser.gatherUsageStats", "false", "--client.toolbarMode", "minimal", "--runner.magicEnabled", "false",
                          "--theme.base", "light", "--theme.primaryColor", "#2f6fdb"], env=env),
    ]
    console.print(f"Web app: http://{host}:{port}   (API on 127.0.0.1:{api_port}). Ctrl+C to stop.")
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(timeout=10)


@app.command()
def briefing(
    summary: Annotated[bool, typer.Option("--assess", help="Use Claude for news and drop alerts (needs ANTHROPIC_API_KEY)")] = False,
    all_alerts: Annotated[bool, typer.Option("--all-alerts", help="Show every current drop, ignore and keep the alert memory")] = False,
    send: Annotated[bool, typer.Option("--send", help="Also send it to Telegram (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)")] = False,
    config: ConfigOpt = Path("config.yaml"),
    refresh: RefreshOpt = False,
) -> None:
    """Short daily briefing: market, P&L, thesis-relevant news, any alert, or "no action needed"."""
    from dotenv import load_dotenv

    load_dotenv(".env", override=False)
    from portfolio_agent.alerts import build_alert, detect_drops
    from portfolio_agent.assessment import assess
    from portfolio_agent.briefing import build_briefing, render_briefing
    from portfolio_agent.config import Secrets
    from portfolio_agent.llm import AnthropicLLM, LLMError
    from portfolio_agent.llm.summarize import summarize_news

    cfg = load_config(config)
    pf = _load(None, None, config)
    provider = _provider(config, refresh)
    llm = None
    if summary:
        key = Secrets().anthropic_api_key
        if key:
            llm = AnthropicLLM(key.get_secret_value(), cfg.llm.summary_model, cfg.llm.max_tokens)
        else:
            console.print("[yellow]--assess needs ANTHROPIC_API_KEY: using headline matching instead.[/yellow]")
    with console.status("Building briefing…"):
        a = assess(pf, cfg, provider)
        service = _news_service(cfg, config, refresh)
        news = {}
        for p in pf.open_positions():
            prof, res = a.profiles.get(p.ticker), a.resolutions.get(p.ticker)
            if res is None or res.symbol is None or (prof and prof.quote_type == "ETF"):
                continue
            bundle = service.collect(p.ticker, res.symbol.replace("-", "."), prof.name if prof else None,
                                     cfg.news.lookback_days, cfg.news.max_items_per_ticker)
            result = None
            if llm and bundle.items:
                try:
                    result = summarize_news(llm, bundle)
                except LLMError as exc:
                    a.issues.append(f"{p.ticker}: news summary failed ({exc})")
            news[p.ticker] = (bundle, result)
        from portfolio_agent.alerts.state import record, split_new
        from portfolio_agent.cache import Store

        store, now = Store(cfg.market_data.db_path), datetime.now(UTC)
        events = detect_drops(a.histories, cfg.risk)
        fresh, seen = (events, []) if all_alerts else split_new(store, events, now)
        alerts = [build_alert(llm, e, news.get(e.ticker, (None, None))[0], a.profiles.get(e.ticker), cfg.profile)
                  for e in fresh]
        if not all_alerts:
            record(store, fresh, now)
        still_open = [f"{e.ticker} (reported {at:%d %b})" for e, at in seen]
    text = render_briefing(build_briefing(a, news, alerts, now, still_open))
    console.print(escape(text))
    if send:
        from portfolio_agent.services.telegram import TelegramError
        from portfolio_agent.services.telegram import send as tg_send

        try:
            n = tg_send(text + "\n\nInformational only, not financial advice.")
            console.print(f"[green]Sent to Telegram ({n} message(s)).[/green]")
        except TelegramError as exc:
            console.print(f"[red]Telegram: {escape(str(exc))}[/red]")
            raise typer.Exit(1) from None
    console.print(f"\n[dim italic]{DISCLAIMER}[/dim italic]")


@app.command()
def watch() -> None:
    """Run scheduled monitoring and alerts (Phase 5)."""
    _not_yet(5)


if __name__ == "__main__":
    app()
