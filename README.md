# Portfolio Agent

A personal, **advisory-only** agent that monitors a Revolut stock portfolio, tracks market data and news, and produces cited Buy more / Hold / Trim / Sell recommendations.

> ⚠️ **It never places trades and never connects to Revolut or any brokerage.** All output is informational, not financial, investment or tax advice.

## Status

| Phase | Scope | State |
|---|---|---|
| 1 | Scaffold, config, Revolut CSV + YAML parsers, FIFO ledger, FX split, tax flags, `agent import` | ✅ done |
| 2 | Market data (yfinance behind provider interface), SQLite cache, risk metrics, `agent portfolio` / `analyze` / `symbols` | ✅ done |
| 3 | News ingestion (Finnhub + RSS), dedupe and relevance filter, cited Claude summaries (`agent news`) | ✅ built; real Claude calls untested until a key is set |
| 4 | Risk rules, cited Buy more / Hold / Trim / Sell recommendations, `recommendations_log` (`agent recommend`, `agent history`) | ✅ built; real Claude calls untested until a key is set |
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

## News and summaries

```bash
uv run agent news NVDA
```

```bash
uv run agent news --summary
```

- `agent news` fetches company news from Finnhub (needs `FINNHUB_API_KEY`) and RSS feeds (Nasdaq and Seeking Alpha per company, plus general market feeds), then drops off-topic items, removes duplicates (same URL, or near-identical headlines) and ranks what's left. Each kept item gets an id (`N1`, `N2`…) with source, time and link. ETFs are skipped, since company news doesn't apply. If nothing relevant exists it says so.
- `--summary` asks Claude (default `claude-haiku-5-5`, set under `llm:`) for a short summary of those items. It needs `ANTHROPIC_API_KEY` in `.env`. The prompt contains only the company name, ticker and the news text: never your quantities, values or P&L.
- **Every point in a summary must cite item ids, and every number in it must appear in the cited items.** Points that fail either check are retried once, then dropped, and the output says how many were rejected. The output shows the facts (the items) first and the model's assessment separately, labelled as opinion.
- News text is treated as untrusted data: the model is told to ignore instructions inside it.
- Feeds change. A feed that returns nothing, or stale items, is reported rather than hidden. The MarketWatch feed was removed from the defaults because it stopped updating in 2025. Seeking Alpha's feed is for personal, non-commercial use.
- Raw news is cached in `data/agent.db` (15 minutes by default) and falls back to the last cached copy, marked STALE, if a source fails.

## Recommendations

```bash
uv run agent recommend
```

```bash
uv run agent recommend NVDA --no-llm
```

```bash
uv run agent history
```

- **Your rules come first.** `risk:` limits (position, ETF, sector, currency, stop-loss, drawdown reviews, big moves, volume spikes, earnings window) and `profile:` exclusions are checked in code. A rule can forbid *Buy more* or set a cautious baseline (over the position cap → *Trim* or *Sell*; past stop-loss → *Sell*). The model cannot override them: if it picks a disallowed action, the baseline is used and the output says so.
- **Claude reasons inside those limits** (`llm.recommendation_model`, default `claude-sonnet-5-5`). It gets numbered evidence (F1… computed facts and your rule flags, N1… news headlines) and must cite ids. Every number in a point must appear in the cited evidence, or the point is retried once and then dropped. If nothing survives, you get the rule-based baseline, labelled "rules only".
- **No call on bad data.** If the price is missing or stale, the result is *No call*.
- `--no-llm` skips the model and news entirely. Without `ANTHROPIC_API_KEY` it falls back to this automatically.
- Every run is appended to `recommendations_log` (action, confidence, model, price and date, weight, full evidence) for later backtesting. `--no-log` skips it.
- Privacy: the model sees weights and % versus cost, never quantities or EUR values unless `llm.share_position_sizes: true`.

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
- Claude receives only the company name, ticker and news text for summaries. Position sizes are never sent unless `llm.share_position_sizes` is turned on (used from Phase 4).
