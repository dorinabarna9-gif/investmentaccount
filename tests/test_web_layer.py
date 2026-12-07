"""Web layer: auth, the API's guards, settings writes and the decision log. No network."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from portfolio_agent.api import auth
from portfolio_agent.services.telegram import chunks

ROOT = Path(__file__).resolve().parent.parent


def test_tokens_sign_and_expire(monkeypatch) -> None:
    monkeypatch.setenv("APP_SECRET", "s1")
    t = auth.issue_token()
    assert auth.verify_token(t)
    assert not auth.verify_token(t, now=time.time() + auth.TOKEN_HOURS * 3600 + 5)
    assert not auth.verify_token(t[:-3] + "AAA")
    assert not auth.verify_token("garbage")
    monkeypatch.setenv("APP_SECRET", "s2")  # rotating the secret signs everyone out
    assert not auth.verify_token(t)


def test_password_check(monkeypatch) -> None:
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    assert not auth.check_password("")  # no password configured: nobody gets in
    monkeypatch.setenv("APP_PASSWORD", "pw")
    assert auth.check_password("pw") and not auth.check_password("pW")


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_PASSWORD", "pw")
    monkeypatch.setenv("APP_SECRET", "test")
    (tmp_path / "investor_profile.yaml").write_text((ROOT / "investor_profile.yaml").read_text())
    (tmp_path / "config.yaml").write_text(f"market_data: {{db_path: {tmp_path}/agent.db}}\n"
                                          f"portfolio: {{path: {tmp_path}/statement.csv}}\n"
                                          f"alerts: {{report_dir: {tmp_path}/reports}}\n")
    monkeypatch.setenv("AGENT_CONFIG", str(tmp_path / "config.yaml"))
    from portfolio_agent.api.main import app
    from portfolio_agent.services import snapshot
    snapshot.invalidate()
    return TestClient(app)


def _login(c) -> dict:
    return {"Authorization": "Bearer " + c.post("/api/login", json={"password": "pw"}).json()["token"]}


def test_every_data_endpoint_needs_a_token(client) -> None:
    for path in ("/api/today", "/api/portfolio", "/api/alerts", "/api/settings/profile", "/api/settings/status",
                 "/api/track", "/api/reports/x.md", "/api/discovery"):
        assert client.get(path).status_code == 401, path
    assert client.get("/api/today", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert client.get("/api/health").status_code == 200


def test_missing_statement_is_a_clear_409(client) -> None:
    r = client.get("/api/today", headers=_login(client))
    assert r.status_code == 409 and "Upload one under Settings" in r.json()["detail"]


def test_profile_edit_round_trip_keeps_other_fields(client, tmp_path) -> None:
    h = _login(client)
    form = client.get("/api/settings/profile", headers=h).json()
    assert form["target_low_pct"] == 12 and form["max_drawdown_pct"] == 30
    form.update(target_low_pct=8, target_high_pct=12, max_drawdown_pct=35, exclusions=["tsla", " "])
    assert client.put("/api/settings/profile", json=form, headers=h).status_code == 200
    saved = yaml.safe_load((tmp_path / "investor_profile.yaml").read_text())
    assert saved["objectives"]["target_annual_return"] == "8-12%"
    assert saved["risk"]["max_tolerated_drawdown_pct"] == 35
    assert saved["style"]["exclusions"] == ["TSLA"]
    assert saved["behaviour"]["on_sharp_drop"] == "warn_and_let_user_decide"  # untouched fields survive
    assert (tmp_path / "investor_profile.yaml.bak").exists()
    form.update(target_low_pct=30, target_high_pct=10)
    assert client.put("/api/settings/profile", json=form, headers=h).status_code == 422


def test_statement_upload_is_validated_before_replacing(client, tmp_path) -> None:
    h = _login(client)
    bad = client.post("/api/settings/statement", headers=h, files={"file": ("s.csv", b"not,a,statement\n1,2,3\n")})
    assert bad.status_code == 422 and not (tmp_path / "statement.csv").exists()
    good = ("Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n"
            "2024-01-19T13:26:11Z,,CASH TOP-UP,,,EUR 100,EUR,1.0000\n"
            "2024-01-19T13:26:37Z,AUM5,BUY - MARKET,0.5,EUR 100,EUR 50,EUR,1.0000\n")
    r = client.post("/api/settings/statement", headers=h, files={"file": ("s.csv", good.encode())})
    assert r.status_code == 200, r.text
    assert r.json()["open_positions"] == 1 and (tmp_path / "statement.csv").exists()


def test_decisions_log(client) -> None:
    from portfolio_agent.services import decisions

    d = decisions.record("NVDA", "hold", "thesis intact", "hold", "low", "-23% from the 20-day high")
    assert decisions.latest("NVDA").id == d.id and decisions.history()[0].note == "thesis intact"
    assert decisions.latest("AAPL") is None


def test_telegram_chunks_split_on_lines() -> None:
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    parts = chunks(text, limit=1000)
    assert all(len(p) <= 1000 for p in parts) and "".join(parts) == text


def test_backup_rotates_and_never_copies_env(tmp_path, monkeypatch) -> None:
    import sqlite3

    from typer.testing import CliRunner

    from portfolio_agent.cli import app as cli

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    with sqlite3.connect(tmp_path / "data/agent.db") as con:
        con.execute("CREATE TABLE t (x)")
        con.execute("INSERT INTO t VALUES (1)")
    (tmp_path / "data/statement.csv").write_text("x")
    (tmp_path / "investor_profile.yaml").write_text("investor: {capital_eur: 1}\n")
    (tmp_path / ".env").write_text("APP_PASSWORD=secret\n")
    for _ in range(3):
        r = CliRunner().invoke(cli, ["backup", "--keep", "2"])
        assert r.exit_code == 0, r.output
        time.sleep(1.05)
    folders = sorted((tmp_path / "data/backups").iterdir())
    assert len(folders) == 2
    names = {p.name for p in folders[-1].iterdir()}
    assert {"agent.db", "statement.csv", "investor_profile.yaml"} <= names and ".env" not in names
    with sqlite3.connect(folders[-1] / "agent.db") as con:
        assert con.execute("SELECT x FROM t").fetchone() == (1,)


def test_track_record_lists_logged_calls_and_only_serves_listed_reports(client, tmp_path) -> None:
    from datetime import UTC, date, datetime

    from portfolio_agent.cache.store import Store
    from portfolio_agent.config import AppConfig
    from portfolio_agent.reco import PositionFacts, assess_position, log_recommendations

    h = _login(client)
    empty = client.get("/api/track", headers=h).json()
    assert empty["latest"] == [] and empty["reports"] == []
    f = PositionFacts(ticker="AAA", weight=0.1, pnl_vs_cost=None, price=10.0, price_as_of=date(2026, 12, 1),
                      price_stale=False, trend=None, rsi14=None, from_52w_high=-0.4)
    log_recommendations(Store(str(tmp_path / "agent.db")), [assess_position(f, AppConfig(), datetime.now(UTC))])
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "daily-2026-12-01.md").write_text("# Daily briefing")
    (tmp_path / "secret.md").write_text("nope")
    t = client.get("/api/track", headers=h).json()
    assert [r["ticker"] for r in t["latest"]] == ["AAA"] and t["reports"] == ["daily-2026-12-01.md"]
    assert client.get("/api/reports/daily-2026-12-01.md", headers=h).json()["markdown"] == "# Daily briefing"
    assert client.get("/api/reports/..%2Fsecret.md", headers=h).status_code == 404


def test_discovery_endpoint_serves_the_latest_run(client, tmp_path) -> None:
    from datetime import UTC, datetime

    from portfolio_agent.cache.store import Store
    from portfolio_agent.discovery.service import DiscoveryRun, save_run

    h = _login(client)
    assert client.get("/api/discovery", headers=h).json() == {"run": None}
    save_run(Store(str(tmp_path / "agent.db")), DiscoveryRun(datetime(2026, 12, 6, tzinfo=UTC), "seed list", 3, [],
                                                            [], ["dry run"], False))
    run = client.get("/api/discovery", headers=h).json()["run"]
    assert run["universe_source"] == "seed list" and run["considered"] == 3 and run["id"] == 1
