"""HTTP API for the web app. Thin: every endpoint calls a function in `services`.

Run with `agent serve` (API + UI) or `uvicorn portfolio_agent.api.main:app`.
"""

from __future__ import annotations

import asyncio
import time

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from pydantic import BaseModel

from portfolio_agent import DISCLAIMER, __version__
from portfolio_agent.api.auth import (
    check_password,
    issue_token,
    password_configured,
    require_auth,
)
from portfolio_agent.ingest.common import ParseError
from portfolio_agent.config import load_config
from portfolio_agent.services import decisions, settings, snapshot, track, views
from portfolio_agent.services.context import config_path
from portfolio_agent.services.telegram import TelegramError, send

app = FastAPI(title="Portfolio agent", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
authed = [Depends(require_auth)]


class LoginIn(BaseModel):
    password: str


class TokenOut(BaseModel):
    token: str


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "auth_configured": password_configured(), "disclaimer": DISCLAIMER}


@app.post("/api/login", response_model=TokenOut)
async def login(body: LoginIn) -> TokenOut:
    if not password_configured():
        raise HTTPException(503, "APP_PASSWORD is not set on the server")
    if not check_password(body.password):
        await asyncio.sleep(1.0)  # slow down guessing
        raise HTTPException(401, "Wrong password")
    return TokenOut(token=issue_token())


def _snap(refresh: bool):
    try:
        return snapshot.get_snapshot(refresh)
    except FileNotFoundError as exc:
        raise HTTPException(409, f"No statement found ({exc.filename}). Upload one under Settings.") from None
    except ParseError as exc:
        raise HTTPException(409, f"Could not read the statement: {exc}") from None


@app.get("/api/today", response_model=views.TodayView, dependencies=authed)
def today(refresh: bool = False) -> views.TodayView:
    return views.today_view(_snap(refresh))


@app.get("/api/portfolio", response_model=views.PortfolioView, dependencies=authed)
def portfolio(refresh: bool = False) -> views.PortfolioView:
    _snap(refresh)
    snap, _ = snapshot.get_risk_review(refresh=False)
    return views.portfolio_view(snap)


@app.get("/api/alerts", response_model=views.AlertsView, dependencies=authed)
def alerts(refresh: bool = False) -> views.AlertsView:
    return views.alerts_view(_snap(refresh))


@app.get("/api/track", response_model=track.TrackView, dependencies=authed)
def track_record() -> track.TrackView:
    return track.track_view(load_config(config_path()))


@app.get("/api/discovery", dependencies=authed)
def discovery() -> dict:
    """The latest discovery run (ideas, buy cases, rejected names). Runs start from `agent discover` or the timer."""
    from pathlib import Path

    from portfolio_agent.cache import Store
    from portfolio_agent.discovery.service import latest_run

    cfg = load_config(config_path())
    if not Path(cfg.market_data.db_path).exists():
        return {"run": None}
    return {"run": latest_run(Store(cfg.market_data.db_path))}


@app.get("/api/reports/{name}", dependencies=authed)
def report(name: str) -> dict:
    try:
        return {"name": name, "markdown": track.read_report(load_config(config_path()), name)}
    except FileNotFoundError:
        raise HTTPException(404, "No such report") from None


@app.post("/api/alerts/decision", response_model=decisions.Decision, dependencies=authed)
def decide(body: views.DecisionIn) -> decisions.Decision:
    snap = _snap(False)
    al = next((a for a in snap.alerts if a.event.ticker == body.ticker), None)
    if al is None:
        raise HTTPException(404, f"No open alert for {body.ticker}")
    return decisions.record(body.ticker, body.choice, body.note.strip()[:1000], al.leaning, al.confidence,
                            "; ".join(al.event.triggers))


@app.get("/api/settings/profile", response_model=settings.ProfileForm, dependencies=authed)
def get_profile() -> settings.ProfileForm:
    return settings.read_profile()[1]


@app.get("/api/settings/themes", dependencies=authed)
def themes() -> list[str]:
    return settings.THEMES


@app.put("/api/settings/profile", response_model=settings.ProfileForm, dependencies=authed)
def put_profile(form: settings.ProfileForm) -> settings.ProfileForm:
    try:
        new = settings.save_profile(form)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    snapshot.invalidate()
    return settings.profile_form(new)


@app.post("/api/settings/statement", response_model=settings.UploadResult, dependencies=authed)
async def upload_statement(file: UploadFile = File(...)) -> settings.UploadResult:
    content = await file.read()
    try:
        res = settings.replace_statement(file.filename or "statement.csv", content)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    snapshot.invalidate()
    return res


@app.get("/api/settings/status", dependencies=authed)
def status() -> dict:
    return {"telegram": settings.telegram_status().model_dump(), "keys": settings.keys_status().model_dump()}


@app.post("/api/settings/telegram/test", dependencies=authed)
def telegram_test() -> dict:
    try:
        n = send(f"Portfolio agent: test message ({time.strftime('%Y-%m-%d %H:%M')}). Telegram is connected.")
    except TelegramError as exc:
        raise HTTPException(502, str(exc)) from None
    return {"sent": n}
