# Portfolio Agent

A personal, **advisory-only** agent that monitors a Revolut stock portfolio, tracks market data and news, and produces cited Buy more / Hold / Trim / Sell recommendations.

> ⚠️ **It never places trades and never connects to Revolut or any brokerage.** All output is informational, not financial, investment or tax advice.

## Status

| Phase | Scope | State |
|---|---|---|
| 1 | Scaffold, config, Revolut CSV + YAML parsers, FIFO ledger, FX split, tax flags, `agent import` | ✅ done |
| 2 | Market data (yfinance behind provider interface), SQLite cache, risk metrics, `agent portfolio` / `analyze` / `symbols` | ✅ done |
| 3 | News ingestion (Finnhub / NewsAPI / RSS), dedupe, Claude per-ticker summaries | ⏳ next |
| 4 | Recommendation engine, risk rules, `recommendations_log` | — |
| 5 | Scheduling, Telegram alerts, daily and weekly Markdown reports | — |
| 6 | (optional) Streamlit dashboard, recommendation backtest | — |

## Setup

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
```

```bash
cp config.example.yaml config.yaml
```

```bash
cp .env.example .env
```

`config.yaml`, `.env`, `holdings.yaml` and `data/` are all git-ignored. Secrets go **only** in `.env`.

## Getting your holdings in

Revolut has no public API for retail stock accounts, and this project does not scrape or log in to Revolut. Use one of these instead:

**A. Revolut CSV.** In the app: *Invest → Stocks → ⋯ → Documents → Account statement*, choose the full date range, export as Excel/CSV and save it as `data/statement.csv`. Export from the account's first transaction. A partial history gives wrong cost basis, and the agent warns about oversells and negative cash when it sees one.

**B. Manual YAML.** Copy `holdings.example.yaml` to `holdings.yaml` and edit it.

```bash
uv run agent import data/statement.csv
```

```bash
uv run agent import data/statement.csv --lots
```

```bash
uv run agent import holdings.yaml --json
```

## Market data commands

```bash
uv run agent symbols
```

```bash
uv run agent portfolio
```

```bash
uv run agent analyze NVDA
```

- `symbols` maps Revolut tickers to Yahoo symbols. European ETFs need an exchange suffix (`SAP` → `SAP.DE`). Auto-matches are only accepted when the listing trades in your position's currency and is priced within 0.5–2× your own last trade. Pin the confirmed ones under `symbols:` in `config.yaml`.
- `portfolio` shows a market snapshot, holdings valued in EUR (with the FX effect split out), allocation, concentration, risk metrics and a benchmark comparison. Values over your config limits are shown in red.
- `analyze TICKER` shows price, technicals (SMAs, RSI, 52-week range, volume, volatility, returns), fundamentals and your position. It works for any ticker; pass `--symbol` for non-US listings that aren't in your portfolio.
- Add `--refresh` to bypass the cache. Prices are cached for 30 min and profiles for 24 h in `data/agent.db`, which also keeps every fetched daily bar for later backtesting.

**Data-quality safeguards**
- Each figure shows its source and as-of date. Prices older than `max_price_age_days` are flagged STALE. If a refresh fails, the last cached copy is used and labelled stale.
- Yahoo's long-range series can lag by a day, so the newest short-window bars are merged in.
- Some Yahoo histories aren't split-adjusted (seen around a 1:60 ETF split). The split ratio from your statement is used to rescale them, with a note. Any other one-day move above ±60% is flagged, not silently corrected.
- Yahoo returns the last earnings date when the next one isn't scheduled yet. It is shown as "Last earnings", never as "Next".
- Risk metrics are a simulation: today's share counts priced over the past year in EUR. They describe the risk you hold now, not your past track record. ETFs show as "no look-through" for sector and country; holdings inside ETFs aren't fetched.

## How the numbers are calculated

- **Cost basis** is the cash actually paid (Revolut's *Total Amount*), so commissions are included. If *Total Amount* differs from quantity × price, the gap is recorded as a trade fee.
- **Realised P&L** uses FIFO lots. The app's weighted-average cost is shown too, labelled "Revolut/WAC", so you can reconcile with what Revolut displays.
- **Base currency (EUR).** Each trade is converted at its own FX rate from the statement. If a rate is missing, the EUR figure shows `n/a` with a warning. It is never guessed.
- **FX effect.** `EUR P&L = price effect + FX effect`, where price effect = (V − C)/r_now and FX effect = C/r_now − C_EUR. Rates are quoted as USD per EUR.
- **FX Rate column.** The default reading is *USD per EUR* (≈ 1.08). If your EUR cost basis looks inverted, set `revolut.fx_rate_convention: base_per_quote`.
- **Stock splits.** The split row's quantity is read as the number of shares added (negative for a reverse split). Total cost is unchanged.
- **Tax flags** cover gains or losses realised this year, lots about to cross a holding-period threshold (configurable), and dividends that may carry withholding tax. These are flags only, never advice.

## Tests

```bash
uv run pytest
```

The parser and ledger tests use synthetic statements in `tests/fixtures/`. The same history is written in both the current and the legacy export format, and every expected figure was calculated by hand. The docstring in `tests/test_ledger.py` shows the working.

## Privacy

- Portfolio data stays on your machine. From Phase 2, data providers receive ticker symbols only, never quantities or values.
- From Phase 3, Claude receives an evidence pack for analysis. Sharing position sizes with it can be turned off.
