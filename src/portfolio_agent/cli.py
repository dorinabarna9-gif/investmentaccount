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


def _research(cfg, store):
    """Source registry plus the EDGAR collector (None when SEC_USER_AGENT is not set; the review says so)."""
    from portfolio_agent.research.edgar import Edgar
    from portfolio_agent.research.http import PoliteHttp
    from portfolio_agent.research.registry import load_registry

    registry = load_registry(cfg.research.sources_path)
    ua = registry.setting("SEC_USER_AGENT") if "sec_edgar" in registry.sources else None
    if not ua:
        console.print("[yellow]SEC_USER_AGENT is not set in .env: primary filings (EDGAR) are skipped.[/yellow]")
        return registry, None
    return registry, Edgar(PoliteHttp(store, registry), ua)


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
    review: Annotated[bool, typer.Option("--review/--no-review", help="Run Claude thesis reviews for flagged "
                                                                      "holdings (uses the review model)")] = False,
    weekly: Annotated[bool, typer.Option("--weekly", help="Full report adds 1-week moves and portfolio risk")] = False,
    save: Annotated[bool, typer.Option("--save/--no-save", help="Write the full Markdown report to alerts.report_dir")] = True,
    config: ConfigOpt = Path("config.yaml"),
    refresh: RefreshOpt = False,
) -> None:
    """Short daily briefing: market, P&L, thesis-relevant news, thesis-review flags, any alert, or "no action
    needed". Also logs today's recommendations (for `agent backtest`) and saves the full Markdown report."""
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
        from portfolio_agent.reco import assess_position, build_facts, log_recommendations

        recs = [assess_position(f, cfg, a.generated_at) for f in build_facts(a, pf, cfg)]
    if review:
        recs = _reviews(recs, a, cfg, config, provider, refresh, {r.ticker for r in recs if r.needs_review})
    log_recommendations(store, recs)
    text = render_briefing(build_briefing(a, news, alerts, now, still_open, recs))
    console.print(escape(text))
    if save:
        from portfolio_agent.alerts.report import build_report

        out = Path(cfg.alerts.report_dir) / f"{'weekly' if weekly else 'daily'}-{a.generated_at:%Y-%m-%d}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(build_report(a, recs, weekly), encoding="utf-8")
        console.print(f"[dim]Full report: {escape(str(out))}[/dim]")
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
def sources(config: ConfigOpt = Path("config.yaml")) -> None:
    """Show the source registry: tiers, rate limits, and which sources are usable right now."""
    from portfolio_agent.research.registry import load_registry

    reg = load_registry(load_config(config).research.sources_path)
    t = Table(title=f"Sources ({escape(str(load_config(config).research.sources_path))})")
    for col in ("Source", "Type", "Tier", "Rate limit", "Cache", "Status"):
        t.add_column(col)
    for sid, s in reg.sources.items():
        miss = reg.missing(sid)
        t.add_row(sid, s.type, str(s.tier), f"{s.rate_limit_per_sec:g}/s", f"{s.cache_ttl_hours:g} h",
                  "[green]ready[/green]" if not miss else f"[yellow]needs {', '.join(miss)} in .env[/yellow]")
    console.print(t)
    console.print(f"[dim]{len(reg.publishers)} publisher domains tiered; {len(reg.ir_pages)} IR pages.[/dim]")


@app.command()
def filings(ticker: str, config: ConfigOpt = Path("config.yaml"),
            docs: Annotated[bool, typer.Option("--docs/--no-docs", help="Read material 8-K texts")] = True) -> None:
    """Primary-source evidence from SEC EDGAR for one US company (no Claude call, no cost)."""
    from portfolio_agent.cache import Store
    from portfolio_agent.research.edgar_evidence import edgar_evidence

    cfg = load_config(config)
    _, edgar = _research(cfg, Store(cfg.market_data.db_path))
    if edgar is None:
        raise typer.Exit(1)
    with console.status(f"Reading SEC filings for {ticker.upper()}…"):
        items, gaps = edgar_evidence(edgar, ticker.upper(), read_docs=docs)
    for e in items:
        console.print(f"[bold]{e.id}[/bold] [dim]tier {e.tier} · {escape(e.source)} · {e.as_of}"
                      + (f" · {escape(e.url)}" if e.url else "") + "[/dim]")
        console.print(f"  {escape(e.text[:1200])}")
    for g in gaps:
        console.print(f"[yellow]gap: {escape(g)}[/yellow]")


def _review_llm(cfg):
    from portfolio_agent.config import Secrets
    from portfolio_agent.llm import AnthropicLLM

    key = Secrets().anthropic_api_key
    if not key:
        return None
    return AnthropicLLM(key.get_secret_value(), cfg.llm.review_model, cfg.llm.review_max_tokens,
                        effort=cfg.llm.review_effort, fallbacks=True)


def _panel_llm(cfg):
    """The model behind the three panel analysts (financial health, news, market trends), or None."""
    from portfolio_agent.config import Secrets
    from portfolio_agent.llm import AnthropicLLM

    key = Secrets().anthropic_api_key
    if not (cfg.llm.panel and key):
        return None
    return AnthropicLLM(key.get_secret_value(), cfg.llm.panel_model, cfg.llm.panel_max_tokens, fallbacks=True)


def _holding_news(cfg, config: Path, refresh: bool, ticker: str, symbol: str | None, name: str | None):
    if not symbol:
        return None
    try:
        return _news_service(cfg, config, refresh).collect(ticker, symbol.replace("-", "."), name,
                                                           max(cfg.news.lookback_days, 30), 12)
    except Exception as exc:  # news is evidence, not a precondition
        console.print(f"[dim]{escape(ticker)}: news unavailable ({escape(str(exc)[:80])})[/dim]")
        return None


def _reviews(recs, a, cfg, config: Path, provider, refresh: bool, which: set[str]):
    """Run thesis reviews for the tickers in `which`; returns updated recommendations."""
    from portfolio_agent.cache import Store
    from portfolio_agent.llm import LLMError
    from portfolio_agent.reco.service import review_holding

    if not which:
        return recs
    llm = _review_llm(cfg)
    if llm is None:
        console.print("[yellow]Thesis reviews need ANTHROPIC_API_KEY; showing flags only.[/yellow]")
        return recs
    store = Store(cfg.market_data.db_path)
    registry, edgar = _research(cfg, store)
    panel_llm = _panel_llm(cfg)
    out, tin, tout = [], 0, 0
    for r in recs:
        if r.ticker not in which:
            out.append(r)
            continue
        news = _holding_news(cfg, config, refresh, r.ticker, r.facts.symbol, r.facts.name)
        who = (f"the analyst panel ({cfg.llm.panel_model}) and {cfg.llm.review_model}" if panel_llm
               else cfg.llm.review_model)
        with console.status(f"Reviewing {r.ticker} with {who}… (this can take a few minutes)"):
            try:
                r2, res = review_holding(r, a, cfg, provider, store, llm, news, edgar=edgar, registry=registry,
                                         panel_llm=panel_llm)
                tin, tout = tin + res.input_tokens, tout + res.output_tokens
                out.append(r2)
            except LLMError as exc:
                console.print(f"[red]{escape(r.ticker)}: review failed: {escape(str(exc))}[/red]")
                out.append(r)
    if tin:
        models = f"{cfg.llm.panel_model} + {cfg.llm.review_model}" if panel_llm else cfg.llm.review_model
        console.print(f"[dim]Claude usage: {tin:,} input + {tout:,} output tokens ({models}).[/dim]")
    return out


@app.command()
def recommend(
    ticker: Annotated[str | None, typer.Argument(help="Review only this holding")] = None,
    review: Annotated[str, typer.Option("--review", help="Which holdings get a thesis review: flagged | all | none")]
    = "flagged",
    log: Annotated[bool, typer.Option("--log/--no-log", help="Store the result in recommendations_log")] = True,
    config: ConfigOpt = Path("config.yaml"),
    refresh: RefreshOpt = False,
) -> None:
    """Thesis-based recommendations. Flags (mandate, concentration, large drawdown) trigger a review; only the
    review decides Buy more / Hold / Trim / Sell."""
    from portfolio_agent.assessment import assess
    from portfolio_agent.cache import Store
    from portfolio_agent.reco import assess_position, build_facts, log_recommendations
    from portfolio_agent.render import render_recommendations

    cfg = load_config(config)
    pf = _load(None, None, config)
    provider = _provider(config, refresh)
    with console.status("Fetching market data…"):
        a = assess(pf, cfg, provider, include_macro=False)
    recs = [assess_position(f, cfg, a.generated_at) for f in build_facts(a, pf, cfg)]
    if ticker:
        recs = [r for r in recs if r.ticker == ticker.upper()]
        if not recs:
            console.print(f"[red]{escape(ticker.upper())} is not an open position.[/red]")
            raise typer.Exit(1)
        which = {recs[0].ticker}
    else:
        which = {r.ticker for r in recs if review == "all" or (review == "flagged" and r.needs_review)}
    recs = _reviews(recs, a, cfg, config, provider, refresh, which)
    render_recommendations(console, recs, a.issues)
    if log and recs:
        log_recommendations(Store(cfg.market_data.db_path), recs)
        console.print("[dim]Logged to recommendations_log (see `agent history`).[/dim]")


@app.command()
def thesis(
    ticker: str,
    confirm: Annotated[bool, typer.Option("--confirm", help="Mark the latest version as confirmed by you")] = False,
    config: ConfigOpt = Path("config.yaml"),
) -> None:
    """Show a holding's investment thesis and its version history."""
    from portfolio_agent.cache import Store
    from portfolio_agent.reco import thesis as ts

    store = Store(load_config(config).market_data.db_path)
    if confirm:
        v = ts.confirm(store, ticker)
        console.print(f"Confirmed v{v.version}." if v else "No thesis on file yet. Run `agent recommend TICKER`.")
    versions = ts.history(store, ticker)
    if not versions:
        console.print("No thesis on file yet. Run `agent recommend TICKER` to have one drafted.")
        return
    cur = versions[-1]
    th = cur.thesis
    console.print(f"[bold]{escape(ticker.upper())}[/bold] thesis v{cur.version} ({cur.status}, by {cur.author}, "
                  f"{cur.created_at:%Y-%m-%d})")
    console.print(escape(th.why_own))
    console.print("[bold]Must remain true[/bold]")
    for x in th.must_remain_true:
        console.print(f"  • {escape(x)}")
    console.print("[bold]Would prove it wrong[/bold]")
    for x in th.would_prove_wrong:
        console.print(f"  • {escape(x)}")
    console.print(f"Horizon: {escape(th.horizon)}")
    if len(versions) > 1:
        console.print("[dim]History:[/dim]")
        for v in versions:
            console.print(f"[dim]  v{v.version} {v.created_at:%Y-%m-%d} {v.status} by {v.author}: {escape(v.reason)}[/dim]")


@app.command()
def history(
    ticker: Annotated[str | None, typer.Argument(help="Filter by ticker")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n")] = 20,
    config: ConfigOpt = Path("config.yaml"),
) -> None:
    """Past recommendations from recommendations_log."""
    from portfolio_agent.cache import Store
    from portfolio_agent.reco import recent

    rows = recent(Store(load_config(config).market_data.db_path), ticker, limit)
    if not rows:
        console.print("No recommendations logged yet. Run `agent recommend`.")
        return
    t = Table(title="recommendations_log")
    for col in ("When (UTC)", "Ticker", "Action", "Confidence", "Price", "Top reason"):
        t.add_column(col)
    for r in rows:
        t.add_row(r["generated_at"][:16].replace("T", " "), r["ticker"], r["action"], r["confidence"],
                  "n/a" if r["price"] is None else f"{r['price']:,.2f}", escape(r.get("summary", "")[:120]))
    console.print(t)


def _run_cycle(cfg, config: Path, refresh: bool, weekly: bool = False, write_report: bool = False,
               alert: bool = False, quiet: bool = False, review_flagged: bool = False) -> str:
    """One assess → recommend → (report) → (alert) pass. Returns the Markdown briefing."""
    from portfolio_agent.alerts.notify import format_alerts, mark_sent, new_alerts, select_alerts
    from portfolio_agent.alerts.report import build_report
    from portfolio_agent.assessment import assess
    from portfolio_agent.cache import Store
    from portfolio_agent.reco import assess_position, build_facts, log_recommendations

    pf = _load(None, None, config)
    provider = _provider(config, refresh)
    a = assess(pf, cfg, provider, include_macro=True)
    recs = [assess_position(f, cfg, a.generated_at) for f in build_facts(a, pf, cfg)]
    if review_flagged:
        recs = _reviews(recs, a, cfg, config, provider, refresh, {r.ticker for r in recs if r.needs_review})
    store = Store(cfg.market_data.db_path)
    log_recommendations(store, recs)
    md = build_report(a, recs, weekly)
    if write_report:
        out = Path(cfg.alerts.report_dir) / f"{'weekly' if weekly else 'daily'}-{a.generated_at:%Y-%m-%d}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding="utf-8")
        if not quiet:
            console.print(f"[green]Wrote {escape(str(out))}[/green]")
    if alert:
        fresh = new_alerts(store, select_alerts(recs), a.generated_at, cfg.alerts.cooldown_hours)
        if fresh:
            notifier = _notifier(cfg)
            try:
                notifier.send(format_alerts(fresh))
                mark_sent(store, fresh, a.generated_at)
            except Exception as exc:  # delivery failure must not stop monitoring, and is not marked as sent
                console.print(f"[red]Alert delivery failed: {escape(str(exc))}[/red]")
        elif not quiet:
            console.print("[dim]No new alerts.[/dim]")
    return md


def _notifier(cfg):
    from portfolio_agent.alerts import TelegramNotifier, TerminalNotifier
    from portfolio_agent.config import Secrets

    if cfg.alerts.channel == "telegram":
        s = Secrets()
        if s.telegram_bot_token and s.telegram_chat_id:
            return TelegramNotifier(s.telegram_bot_token.get_secret_value(), s.telegram_chat_id.get_secret_value())
        console.print("[yellow]Telegram selected but TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are not set: "
                      "printing alerts in the terminal instead.[/yellow]")
    return TerminalNotifier(console)


@app.command()
def watch(
    once: Annotated[bool, typer.Option("--once", help="Run a single check and exit (for cron or systemd)")] = False,
    interval: Annotated[int | None, typer.Option("--interval", help="Minutes between checks")] = None,
    config: ConfigOpt = Path("config.yaml"),
) -> None:
    """Check the portfolio on a schedule and alert on new rule flags. Ctrl+C to stop."""
    import time

    cfg = load_config(config)
    minutes = interval or cfg.alerts.watch_interval_minutes
    while True:
        try:
            _run_cycle(cfg, config, refresh=True, alert=True, quiet=not once)
            console.print(f"[dim]{datetime.now(UTC):%Y-%m-%d %H:%M} UTC: check done.[/dim]")
        except typer.Exit:
            raise
        except Exception as exc:  # keep the loop alive across network or data errors
            console.print(f"[red]Check failed: {escape(type(exc).__name__)}: {escape(str(exc))}[/red]")
            if once:
                raise typer.Exit(1) from None
        if once:
            return
        time.sleep(minutes * 60)


@app.command()
def backtest(
    horizons: Annotated[str, typer.Option("--horizons", help="Comma-separated days")] = "5,20,60",
    config: ConfigOpt = Path("config.yaml"),
) -> None:
    """How past recommendations did afterwards (vs benchmark), from recommendations_log and the price archive."""
    from portfolio_agent.cache import Store
    from portfolio_agent.reco.backtest import backtest as run_backtest

    cfg = load_config(config)
    hz = tuple(int(x) for x in horizons.split(","))
    res = run_backtest(Store(cfg.market_data.db_path), hz, cfg.benchmark)
    rows = res.summary()
    if not rows:
        console.print("Nothing to evaluate yet: a horizon must fully elapse after a logged recommendation "
                      "(run `agent recommend` regularly, e.g. via `agent watch`).")
    else:
        t = Table(title=f"Recommendation outcomes (price return, benchmark {cfg.benchmark})")
        for col in ("Action", "Days", "N", "Avg return", "Avg vs benchmark", "Hit rate"):
            t.add_column(col, justify="right" if col != "Action" else "left")
        for r in rows:
            t.add_row(r["action"], str(r["horizon"]), str(r["n"]), f"{r['avg_return'] * 100:+.1f}%",
                      "n/a" if r["avg_excess"] is None else f"{r['avg_excess'] * 100:+.1f}%",
                      "n/a" if r["hit_rate"] is None else f"{r['hit_rate'] * 100:.0f}%")
        console.print(t)
        console.print("[dim]Hit = Buy more then price rose, or Trim/Sell then price fell. Local-currency prices, "
                      "no FX. Small samples are anecdotes, not evidence.[/dim]")
    if res.skipped:
        console.print("[dim]Skipped: " + ", ".join(f"{k} ({v})" for k, v in res.skipped.items()) + "[/dim]")
    console.print(f"[dim italic]{DISCLAIMER}[/dim italic]")


def _show_idea(idea: dict) -> None:
    """The full case for one idea."""
    console.print(f"[bold]{escape(idea['name'] or idea['symbol'])} ({escape(idea['symbol'])})[/bold]  "
                  f"{idea['lane']} · {idea.get('verdict') or 'not reviewed'}"
                  f"{', ' + idea['conviction'] + ' conviction' if idea.get('conviction') else ''} · "
                  f"about {idea['sizing']['eur']:,.0f} EUR ({idea['sizing']['weight']:.0%})")
    console.print(f"[dim]{escape(idea.get('sector') or '')} · {escape(idea.get('country') or '')} · theme "
                  f"{escape(idea.get('theme') or 'none')} · evidence: {escape(idea.get('evidence_depth') or '')} · "
                  f"score {idea['score']:.2f} ({', '.join(f'{k} {v:.2f}' for k, v in idea['factors'].items())})[/dim]")
    if idea["sizing"].get("note"):
        console.print(f"[yellow]Size: {escape(idea['sizing']['note'])}[/yellow]")
    c = idea.get("case")
    if not c:
        console.print("No buy case: this idea was ranked by the screen only (dry run or no Claude key).")
        return

    def cl(x: dict) -> str:
        return f"{x['text']} [{', '.join(x['cites'])}]"

    console.print(f"\n[bold]Buy case[/bold]\n{escape(cl(c['buy_case']))}")
    console.print(f"\n[bold]What must happen[/bold] (for a return in your target range; not a forecast)\n"
                  f"{escape(cl(c['what_must_happen']))}")
    console.print(f"\n[bold]Valuation: {c['valuation_view']}[/bold]")
    for v in c["valuation"]:
        console.print(escape(f"  • {cl(v)}"))
    console.print("\n[bold]Risks[/bold]")
    for v in c["risks"]:
        console.print(escape(f"  • {cl(v)}"))
    console.print(f"\n[bold]Case against[/bold]\n{escape(cl(c['counter_argument']))}")
    console.print(f"\n[bold]Portfolio fit[/bold]\n{escape(c['portfolio_fit'])}")
    if c.get("replaces"):
        console.print(f"[bold]Would replace[/bold]: {escape(c['replaces'])}")
    t = c["thesis"]
    console.print(f"\n[bold]Draft thesis[/bold] ({escape(t['horizon'])})\n{escape(t['why_own'])}")
    for x in t["must_remain_true"]:
        console.print(escape(f"  ✓ {x}"))
    for x in t["would_prove_wrong"]:
        console.print(escape(f"  ✗ {x}"))
    if idea.get("panel"):
        console.print("\n[bold]Analyst panel[/bold]")
        for v in idea["panel"]["views"]:
            console.print(escape(f"  {v['title']}: {v['leaning'] or 'no view'} ({v['confidence'] or '-'})"))
    gaps = c.get("data_limitations", []) + idea.get("data_gaps", [])
    if gaps:
        console.print("\n[bold]Data limitations[/bold]")
        for g in gaps:
            console.print(f"[yellow]  • {escape(g)}[/yellow]")
    console.print("\n[bold]Evidence[/bold]")
    for e in c.get("evidence", []):
        console.print(escape(f"  {e['id']} ({e['source']}, {e['as_of']}): {e['text'][:160]}"), style="dim")


@app.command()
def discover(
    report: Annotated[str | None, typer.Option("--report", help="Show the full case for one idea from the last run")]
    = None,
    adopt: Annotated[str | None, typer.Option("--adopt", help="Copy an idea's draft thesis into your theses")] = None,
    as_ticker: Annotated[str | None, typer.Option("--as", help="With --adopt: your Revolut ticker for it")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Screen and score only; no Claude calls")] = False,
    last: Annotated[bool, typer.Option("--last", help="Show the last run instead of starting a new one")] = False,
    send: Annotated[bool, typer.Option("--send", help="Send the short digest to Telegram")] = False,
    config: ConfigOpt = Path("config.yaml"),
    refresh: RefreshOpt = False,
) -> None:
    """New ideas that fit investor_profile.yaml: screen, score, then a buy case from the analyst panel."""
    from portfolio_agent.cache import Store
    from portfolio_agent.discovery import service as disc

    cfg = load_config(config)
    store = Store(cfg.market_data.db_path)
    if report or adopt:
        run = disc.latest_run(store)
        sym = report or adopt
        idea = disc.find_idea(run, sym)
        if idea is None:
            console.print(f"[red]{escape(sym.upper())} is not an idea in the last discovery run.[/red]")
            raise typer.Exit(1)
        if report:
            _show_idea(idea)
            console.print(f"\n[dim italic]{DISCLAIMER}[/dim italic]")
            return
        try:
            v = disc.adopt(store, idea, as_ticker)
        except ValueError as exc:
            console.print(f"[red]{escape(str(exc))}[/red]")
            raise typer.Exit(1) from None
        console.print(f"Saved the draft thesis for {escape(v.ticker)} as v{v.version} ({v.status}). Check it with "
                      f"`agent thesis {escape(v.ticker)}`. Nothing was bought.")
        return

    if last:
        d = disc.latest_run(store)
        if d is None:
            console.print("No discovery run yet. Run `agent discover`.")
            raise typer.Exit(1)
    else:
        from portfolio_agent.assessment import assess
        from portfolio_agent.risk_review import build_risk_review

        pf = _load(None, None, config)
        provider = _provider(config, refresh)
        with console.status("Reading your portfolio…"):
            a = assess(pf, cfg, provider, include_macro=False)
            try:
                rr = build_risk_review(pf, cfg, provider, a)
            except Exception as exc:  # the stress check is optional for sizing
                console.print(f"[dim]stress check unavailable ({escape(str(exc)[:80])})[/dim]")
                rr = None
        holdings = disc.holdings_from(a, pf, rr)
        llm = None if dry_run else _review_llm(cfg)
        panel_llm = None if dry_run else _panel_llm(cfg)
        registry, edgar = _research(cfg, store)

        def news_for(c):
            return _holding_news(cfg, config, refresh, c.symbol, c.symbol, c.name)

        with console.status("Discovery…") as status:
            run = disc.run_discovery(cfg, provider, store, holdings, llm=llm, panel_llm=panel_llm, news_for=news_for,
                                     edgar=edgar, registry=registry, dry_run=dry_run,
                                     progress=lambda m: status.update(m))
        d = run.to_dict()
        d["id"] = run.id
        if run.input_tokens:
            console.print(f"[dim]Claude usage: {run.input_tokens:,} input + {run.output_tokens:,} output tokens.[/dim]")

    table = Table(title=f"Discovery {d['generated_at'][:10]}: {d['considered']} names from the {d['universe_source']}")
    for col in ("#", "Idea", "Lane", "Call", "Score", "Size (EUR)", "Why"):
        table.add_column(col)
    for i in d["ideas"]:
        why = (i["case"]["buy_case"]["text"][:110] + "…") if i.get("case") else ", ".join(
            f"{k} {v:.2f}" for k, v in i["factors"].items())
        call = f"{i['verdict']} ({i['conviction']})" if i.get("verdict") else "not reviewed"
        table.add_row(str(i["rank"]), escape(f"{i['name'] or i['symbol']} ({i['symbol']})"), i["lane"], call,
                      f"{i['score']:.2f}", f"{i['sizing']['eur']:,.0f}", escape(why))
    console.print(table)
    if not d["ideas"]:
        console.print("Nothing fits your profile well enough this time. Holding what you have is fine.")
    rej = d["rejected"]
    if rej:
        by_stage: dict[str, list] = {}
        for r in rej:
            by_stage.setdefault(r["stage"], []).append(r)
        console.print(f"\n[bold]Considered and rejected ({len(rej)})[/bold]")
        for stage in ("panel", "checks", "financials", "memory", "rank"):
            for r in by_stage.get(stage, []):
                console.print(escape(f"  • {r['name'] or r['symbol']} ({r['symbol']}), {stage}: {r['reason'][:140]}"))
        n_cheap = sum(len(by_stage.get(s, [])) for s in ("filter", "score"))
        if n_cheap:
            console.print(f"[dim]  + {n_cheap} cut by the profile filters or the score (see the web app for "
                          "each reason)[/dim]")
    for n in d["notes"]:
        console.print(f"[yellow]• {escape(n)}[/yellow]")
    console.print("[dim]Full case: agent discover --report TICKER · keep an idea: agent discover --adopt TICKER[/dim]")
    if send:
        from portfolio_agent.services.telegram import TelegramError
        from portfolio_agent.services.telegram import send as tg_send

        try:
            tg_send(disc.digest(d) + "\n\nInformational only, not financial advice.")
            console.print("[green]Sent the digest to Telegram.[/green]")
        except TelegramError as exc:
            console.print(f"[red]Telegram: {escape(str(exc))}[/red]")
            raise typer.Exit(1) from None
    console.print(f"\n[dim italic]{DISCLAIMER}[/dim italic]")


if __name__ == "__main__":
    app()
