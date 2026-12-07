# Portfolio Agent

A personal, **advisory-only** agent that monitors a Revolut stock portfolio, tracks market data and news, and produces cited Buy more / Hold / Trim / Sell recommendations.

> ⚠️ **It never places trades and never connects to Revolut or any brokerage.** All output is informational, not financial, investment or tax advice.

## Status

| Phase | Scope | State |
|---|---|---|
| 1 | Scaffold, config, Revolut CSV + YAML parsers, FIFO ledger, FX split, tax flags, `agent import` | ✅ done |
| 2 | Market data (yfinance behind provider interface), SQLite cache, risk metrics, `agent portfolio` / `analyze` / `symbols` | ✅ done |
| 3 | News ingestion (Finnhub + RSS), dedupe and relevance filter, cited Claude summaries (`agent news`) | ✅ done, checked against the live API |
| 3b | Investor profile (`investor_profile.yaml`) as single source of truth; `agent risk` (target progress, risk fit, historical stress vs drawdown limit, review flags); `agent alerts` (sharp-drop alerts) | ✅ done |
| 4 | Thesis-based recommendations driven by the investor profile: review flags, evidence pack, Claude thesis review with policy checks, versioned theses, `recommendations_log` | ✅ done (rules no longer decide) |
| 5 | Daily briefing (`agent briefing`, `--send` to Telegram), full Markdown reports, alerts with cooldown, `agent watch` | ✅ done; Telegram delivery untested without a bot token |
| 6 | Recommendation backtest (`agent backtest`) | ✅ done |
| 7 | Discovery (`agent discover`): new ideas that fit the investor profile, screened and scored without price rules, then a cited buy case from the analyst panel; EUR sizing, "considered and rejected", weekly Telegram digest, Discovery page | ✅ done, checked offline; the live Yahoo screener is untested from the build machine |
| W1 | Web app: FastAPI + password, Streamlit pages Today / Portfolio / Alerts (with decision log) / Track record / Settings; `agent serve`; Hetzner + Tailscale deploy kit in `deploy/` | ✅ done |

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

## Web app

```bash
APP_PASSWORD='choose-a-long-one' APP_SECRET='another-random-string' uv run agent serve
```

Open http://127.0.0.1:8501 and sign in. The API runs on 127.0.0.1:8765 and the UI only talks to it, so the
front end can be replaced later (see `docs/web-platform-plan.md`). Put `APP_PASSWORD`, `APP_SECRET` and any API
keys in `.env` instead of the command line if you prefer; nothing is hard-coded.

Daily briefing to Telegram (cron, 07:40 on weekdays, from the project folder):

```bash
40 7 * * 1-5  cd /path/to/investmentaccount && uv run agent briefing --send >> data/briefing.log 2>&1
```

## Investor profile

`investor_profile.yaml` is the single source of truth for capital, target, horizon, drawdown tolerance, style and behaviour. It also drives the thesis reviews (see Recommendations). Thresholds you did not state (position caps, drop triggers, thesis-review triggers, minimum position size, the Sharpe and drawdown-per-volatility assumptions used to judge the target) are labelled defaults under `limits:` in `src/portfolio_agent/profile.py`; override any of them under an optional `limits:` key. Risk limits no longer go in `config.yaml`.

```bash
uv run agent risk
```

```bash
uv run agent alerts --assess
```

- `risk` shows progress against the 12-20% target (a benchmark, never a reason to take risk), whether risk looks too high or too low for it, a historical stress test (Feb-Mar 2020, 2022) against your drawdown limit, and concentration/size review flags. Flags start a review, never a trade. It also reports where the profile conflicts with itself.
- `alerts` lists holdings that crossed a drop threshold. With `--assess` Claude explains the move from cited news. A drop alone never produces a trim or add leaning, and without news evidence the leaning is hold at low confidence.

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
- `portfolio` shows a market snapshot, holdings valued in EUR (with the FX effect split out), allocation, concentration, risk metrics and a benchmark comparison. Values over your investor-profile limits are shown in red.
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

## Recommendations: thesis first, not rules

```bash
uv run agent recommend
```

```bash
uv run agent recommend NVDA
```

```bash
uv run agent thesis NVDA
```

No price move, indicator or threshold decides an action. The flow is:

1. **Flags ask for a review; they never decide.** A holding is flagged when it is outside your mandate (`style.exclusions` in `investor_profile.yaml`, matched against ticker or sector), above your weight limit, in a sector above its limit, or more than `limits.review_drawdown_from_high` (default −25%) below its 52-week high. All of these limits come from the investor profile. Drawdown versus *your purchase price* is shown in the P&L only: it says nothing about future returns, so it raises no flag and is never sent to the model.
2. **Context is not a reason.** Trend, RSI, returns, last move, volume and earnings dates are passed to the review as price evidence (`P` items) to describe what happened.
3. **The thesis review decides.** Claude (`llm.review_model`, default `claude-opus-5-5`) reads an evidence pack built in code:
   - financial statements: revenue, margins, cash conversion, balance sheet, approximate ROIC, buybacks or dilution;
   - valuation now and at past fiscal year-ends;
   - a reverse DCF (the growth today's price implies, with the assumptions stated);
   - analyst estimates where available;
   - recent news;
   - your investor profile as `M` items: review horizon, return target (an aspiration), drawdown tolerance, style and themes, portfolio structure and exclusions. Capital is never sent.

   **Analyst panel.** Before the final review, three analyst agents (`llm.panel_model`, default `claude-sonnet-5-5`) look at the holding:
   - the **financial health analyst** reads the P&L, balance sheet and cash flow (filings, vendor fundamentals, estimates);
   - the **news analyst** reads company news and checks it against 8-K filings;
   - the **market trends analyst** reads price behaviour against the benchmark and the macro backdrop (`X` items: indices, rates, VIX, EUR/USD).

   Each one writes a cited brief from its own slice of the evidence, with a Buy more / Hold / Trim / Sell leaning. Then each reads the other two and agrees, challenges or adds, and gives a final leaning. Their claims go through the same citation and number checks, and failing claims are dropped. The debate goes to the reviewer, who weighs arguments rather than votes and makes the call under the same policy checks. A unanimous panel still can't force a sell on price or market context alone. The review shows each analyst's view, whether they changed their mind, and any dissent from the decision. That adds about 6 calls per reviewed holding; set `llm.panel: false` to use the single reviewer only.

   It then judges the holding against its written thesis. The output covers:
   - the thesis status, condition by condition, and what changed since the last call;
   - for drawdowns, whether *the stock fell* or *the business got worse*;
   - what is noise, the valuation view, the evidence for the call and the strongest counter-argument;
   - risks, catalysts and what would change the view;
   - action, confidence, horizon and sizing logic.
4. **Code checks the answer before it's shown:**
   - every claim cites evidence, and every number in it appears in that evidence;
   - Trim or Sell needs an allowed reason (broken thesis, better use of capital, extreme valuation, fundamental or governance problem, your mandate, or a flagged concentration) and non-price evidence;
   - an intact thesis with fair or attractive valuation can't end in Sell on market grounds;
   - Buy more can't rest on momentum.

   A failing answer is retried once. If it fails again, the result is Hold with low confidence and the failures are listed.
5. **Guardrails are notes.** An overweight position gets a "consider trimming for concentration" note with the tradeoff (size vs conviction vs tax), not an automatic Trim. A mandate conflict is stated as your preference, not a market view.

`--review flagged` (the default) reviews flagged holdings, `--review all` reviews every holding, and `--review none` shows flags only and costs nothing. A review costs roughly $0.10–0.20 in tokens.

**Theses.** The first review of a holding drafts a thesis and stores it as `draft_unconfirmed`. Read it with `agent thesis TICKER` and confirm it with `--confirm`. Every later revision is stored as a new version with its reason, and each review is shown the previous call so it can say what changed.

**Privacy.** The model sees market data, financial statements, news and your flags as text. It never sees amounts, quantities or your cost basis. Position weights are sent only if `llm.share_position_sizes: true`.

**Evals.** `uv run pytest -m llm` runs three real-model cases on a fictional company: a scary but irrelevant headline must be called noise with a Hold, a genuine thesis break must be recognised, and a strong run with RSI 84 must not be trimmed. They cost a few cents and are excluded from the normal test run.

## Research sources

```bash
uv run agent sources
```

```bash
uv run agent filings NVDA
```

- **`sources.yaml` is the source registry.** Each source has a type, a reliability tier (1 = primary filings and official data, 2 = data vendors and major news, 3 = commentary and aggregators), a rate limit and a cache lifetime. Domain tiers for news publishers live there too. Adding or re-tiering a source is a config edit.
- **All collectors share one polite HTTP layer.** It enforces each source's rate limit, caches responses in `data/agent.db` (filed documents permanently) and falls back to the last cached copy, marked stale, if a source fails. It never fetches paywalled or login pages.
- **SEC EDGAR (tier 1).** It reads:
  - the filing index;
  - 8-K events with their item codes, including the text of material items (officer changes, restatements, restructurings, impairments, auditor changes);
  - the earnings-release exhibit when it is newer than the latest 10-Q;
  - XBRL financial facts from 10-K and 10-Q filings, naming the XBRL concept behind each balance-sheet figure;
  - Form 4 insider trades, with open-market purchases and sales only and planned (Rule 10b5-1) sales separated from discretionary ones.

  SEC requires a declared identity on every request: set `SEC_USER_AGENT="portfolio-agent you@example.com"` in `.env`. It is sent only to sec.gov. Without it, filings are skipped and reviews say so.
- **In reviews,** filings arrive as `F` evidence items. Every evidence item carries its tier, date and URL, and the reviewer is told to prefer lower tiers, name disagreements, and use 8-Ks to verify news claims.

## Briefings and alerts

```bash
uv run agent briefing
```

```bash
uv run agent briefing --weekly --send
```

```bash
uv run agent watch --once
```

- `briefing` prints the short daily briefing: market, P&L, news that touches a holding, thesis-review flags, sharp-drop alerts, or "no action needed". `--send` sends that text to Telegram, `--assess` uses Claude for news and drop alerts, and `--review` runs thesis reviews for flagged holdings. Every run logs the recommendations (for `agent backtest`) and saves the full Markdown report to `reports/daily-YYYY-MM-DD.md` (`--weekly` adds 1-week moves and risk metrics; `--no-save` skips it).
- **Watch alerts** (`agent watch`) are review flags (a holding needs a thesis review) and validated reviews that suggest acting. Price moves alone do not alert. The same alert isn't repeated within `alerts.cooldown_hours`, and an alert is only recorded as sent after delivery succeeds. Messages contain tickers and rule text only, never quantities or values.
- **Telegram:** create a bot with @BotFather, put `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env`. Without them (or with `alerts.channel: terminal`) alerts print in the terminal.
- **Scheduling:** `agent watch` loops every `alerts.watch_interval_minutes` and survives network errors. For a managed schedule use cron or the systemd timers in `deploy/`, for example `0 8 * * 1-5 cd /path && uv run agent briefing --send` and `0 9 * * 1 cd /path && uv run agent briefing --weekly --send`.

## Discovery: new ideas from your profile

```bash
uv run agent discover --dry-run   # screen and score only, no Claude calls
uv run agent discover             # plus a buy case from the analyst panel for the best 8
uv run agent discover --report MSFT
uv run agent discover --adopt MSFT   # save its draft thesis for you to confirm; nothing is bought
```

A run is a funnel. Only stage 4 calls Claude, so a run costs about as much as reviewing 8 holdings.

1. **Universe.** US and European stocks above 1bn EUR from the Yahoo screener (up to `discovery.universe_max`, default 250), or a committed seed list of large companies when the screener is unavailable. Your holdings, and other listings of the same company, are left out.
2. **Profile filters.** Your markets and instruments (stocks only by default), exclusions, and two lanes: **Core** (at least 10bn EUR market cap, positive operating margin and free cash flow) and **Speculative** (smaller or loss-making, only inside your preferred themes, at most 1 idea, labelled). Every cut has a reason.
3. **Score.** Quality (margins, ROE, FCF margin, leverage), growth (revenue, earnings), valuation (PEG, forward P/E, EV/EBITDA), theme fit and portfolio fit (no extra weight in a sector already at its limit), weighted by `style.primary`. No price, return, momentum or indicator input is used; a test pins that. Core names in the shortlist must also show positive operating income and FCF in each of the last 3 years, or they move to the speculative lane or drop out.
4. **Panel review.** The best 8 get the same evidence pack as a holding (statements, valuation history, reverse DCF, estimates, news, market context, and SEC EDGAR filings for US companies; European names are marked as thinner evidence). The three analysts brief and debate, then a reviewer writes the buy case: Buy, Watch or Reject, with a draft thesis, valuation, the top risks, what must happen for a return in your target range, the case against and portfolio fit. Claims must cite evidence and every number must appear in it; a Buy must rest on fundamentals, filings, estimates or news, never on price. At 8 stocks a Buy must name the holding it would replace. A failing answer is retried once and then dropped, never shown. A name the panel rejected is not re-reviewed for 60 days.
5. **Rank and size.** Up to 5 ideas, Buys first. A core idea starts at 10% of `investor.capital_eur` (about 1,000 EUR on 10k), a speculative one at 3% (about 300 EUR), never above `limits.max_position_weight` or below `limits.min_position_eur`. If adding it would push the historical stress loss near your drawdown limit, the size is reduced or a warning is shown.

Each run is stored in `discovery_runs`; the web app's **Discovery** page shows the latest one, including every rejected name and why. `--send` sends a short-bullet digest to Telegram; on the server the `portfolio-discovery.timer` does that on Sunday evenings. All defaults live under `discovery:` in `src/portfolio_agent/profile.py` and can be overridden with a `discovery:` key in `investor_profile.yaml`; `behaviour.discovery_enabled: false` turns it off.

## Backtest and track record

```bash
uv run agent backtest
```

- `backtest` scores logged recommendations against the price archive: return over 5, 20 and 60 days after each recommendation (`--horizons` to change), the excess over the benchmark, and a hit rate (Buy more then price rose; Trim or Sell then price fell). Hold has no direction, so only its average return shows.
- Only recommendations whose horizon has fully elapsed count, one per ticker per day. Rows logged before symbols were recorded, or without archived prices, are listed as skipped, not guessed. Prices are local-currency adjusted closes with no FX. Treat small samples as anecdotes. It needs `agent briefing`, `agent recommend` or `agent watch` to have been running for a while.
- The web app's **Track record** page shows the latest recommendation per holding and its history, the backtest results and the saved full reports. It reads the database and `reports/` and fetches nothing.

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
- Claude receives the company name, ticker, news, market data and financial statements. It never receives amounts, quantities or your cost basis, and receives position weights only if `llm.share_position_sizes` is turned on.
