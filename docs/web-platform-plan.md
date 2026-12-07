# Web platform plan

Private, single-user web app on top of the existing agent. Advisory only: it never trades.

## Architecture

```
Streamlit UI (web/app.py) ──HTTP + bearer token──▶ FastAPI (api/main.py) ──▶ services/ ──▶ existing agent modules
                                                                                   └──▶ SQLite (data/agent.db)
```

- **services/**: the only place that assembles data for screens. Returns plain pydantic view models (JSON).
  The UI never imports agent modules, so Streamlit can be replaced by React/Next.js against the same API.
- **api/**: FastAPI. One password (`APP_PASSWORD` env var) exchanged for a signed, expiring token. Every
  endpoint except `/api/health` and `/api/login` requires it. Binds to 127.0.0.1 by default.
- **web/**: Streamlit, centered layout, horizontal bar charts and narrow tables so it reads on a phone.
- All keys come from environment variables or `.env` (`APP_PASSWORD`, `APP_SECRET`, `ANTHROPIC_API_KEY`,
  `FINNHUB_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`). Nothing is hard-coded.

## Phases

| Phase | Scope | Depends on |
|---|---|---|
| 1 | Service layer, FastAPI + password auth, Streamlit shell. Pages: Today, Portfolio (holdings, allocation, risk panel vs 30% limit), Alerts (with a log of your decisions), Settings (edit profile, upload CSV, Telegram status). `agent serve` runs both. | built |
| 2 | Theses (one per holding, editable, with sources and dates). Holding detail page. "Run analysis now" for one ticker with progress and token cost. Telegram sending + scheduled daily briefing. | Claude key for model-written parts |
| 3 | Recommendation engine (Hold / Add / Trim / Sell with confidence, thesis-based, no price rules), `recommendations_log`, Track record page (recommendations vs outcomes, which sources helped). | Phase 2 theses |
| 4 | Discovery page: ranked ideas, buy case, valuation, risks, EUR position size, "considered and rejected". | built (`agent discover`, `/api/discovery`) |

Pages whose engine doesn't exist yet show an honest empty state, never sample data.

## Hosting options (nothing is deployed without asking)

| Option | Cost | Pros | Cons |
|---|---|---|---|
| Your computer | free | data never leaves home | must be on at briefing time; phone access needs Tailscale or similar |
| Small VPS (e.g. Hetzner CX22) + Tailscale | ~4-5 EUR/month | always on; not on the public internet at all; plain cron for the briefing; SQLite on a real disk | you patch the server (unattended-upgrades covers most of it) |
| Fly.io | ~2-5 USD/month | managed TLS, volume for SQLite, scheduled machines | public URL (password only), more moving parts |
| Railway / Render | ~5-7 USD/month | simplest deploys | persistent disk and cron are paid add-ons; Render's free tier sleeps |

**Chosen:** a small VPS reachable only over Tailscale (see `deploy/README.md`). For one person's private financial data, not
having a public URL at all beats any password, SQLite and cron just work, and the cost is the lowest of the
always-on options.
