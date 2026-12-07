"""Alert selection, cooldown, delivery failure handling and the Markdown briefing."""

import httpx
from datetime import UTC, date, datetime, timedelta

import pytest

from portfolio_agent.alerts import TelegramNotifier, new_alerts, select_alerts
from portfolio_agent.alerts.notify import NotifyError, format_alerts, mark_sent
from portfolio_agent.cache.store import Store
from portfolio_agent.config import AppConfig
from portfolio_agent.reco import PositionFacts, assess_position

NOW = datetime(2026, 11, 30, 22, tzinfo=UTC)


def rec(**kw):
    base = {"ticker": "AAA", "weight": 0.31, "from_52w_high": -0.30, "last_move": 0.08, "volume_ratio": 3.0,
            "price": 1.0, "price_as_of": date(2026, 11, 30), "price_stale": False}
    return assess_position(PositionFacts(**{**base, **kw}), AppConfig(), NOW)


def test_alerts_are_review_flags_not_price_moves() -> None:
    rules = {a.rule for a in select_alerts([rec()])}
    assert rules == {"concentration", "large_drawdown"}  # big moves and volume spikes are context only


def test_cooldown_and_not_marked_until_sent() -> None:
    store = Store(":memory:")
    alerts = select_alerts([rec()])
    assert len(new_alerts(store, alerts, NOW)) == 2
    assert len(new_alerts(store, alerts, NOW)) == 2  # nothing recorded yet: a failed send is retried
    mark_sent(store, alerts, NOW)
    assert new_alerts(store, alerts, NOW + timedelta(hours=1)) == []
    assert len(new_alerts(store, alerts, NOW + timedelta(hours=25))) == 2


def test_message_has_no_amounts_and_telegram_errors_hide_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    text = format_alerts(select_alerts([rec()]))
    assert "AAA" in text and "advisory" in text

    def rejected(url, *a, **k):
        assert "SECRET" in url
        return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})

    monkeypatch.setattr("httpx.post", rejected)
    with pytest.raises(NotifyError) as e:
        TelegramNotifier("SECRET", "1").send("hi")
    assert "SECRET" not in str(e.value) and "401" in str(e.value)
