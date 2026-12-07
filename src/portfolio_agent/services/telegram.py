"""Send plain text to your Telegram chat. Token and chat id come only from the environment / .env."""

from __future__ import annotations

import httpx

from portfolio_agent.config import Secrets

LIMIT = 4000  # Telegram caps a message at 4096 characters


class TelegramError(Exception):
    pass


def chunks(text: str, limit: int = LIMIT) -> list[str]:
    """Split on line boundaries so no message is cut mid-line."""
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        if len(cur) + len(line) > limit and cur:
            out.append(cur)
            cur = ""
        cur += line
    if cur:
        out.append(cur)
    return out


def send_to(token: str, chat_id: str, text: str, timeout: float = 15.0) -> int:
    """Send `text` to one chat, split into Telegram-sized parts. Returns the number of messages sent."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    sent = 0
    for part in chunks(text):
        try:
            r = httpx.post(url, json={"chat_id": chat_id, "text": part, "disable_web_page_preview": True},
                           timeout=timeout)
        except httpx.HTTPError as exc:
            raise TelegramError(f"Could not reach Telegram: {type(exc).__name__}") from None
        if r.status_code != 200:
            # Never echo the URL: it contains the bot token.
            raise TelegramError(f"Telegram rejected the message (HTTP {r.status_code}): "
                                f"{r.json().get('description', '') if r.headers.get('content-type', '').startswith('application/json') else ''}")
        sent += 1
    return sent


def send(text: str, timeout: float = 15.0) -> int:
    """Send to the chat configured in the environment / .env."""
    s = Secrets()
    if not (s.telegram_bot_token and s.telegram_chat_id):
        raise TelegramError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set in the environment or .env")
    return send_to(s.telegram_bot_token.get_secret_value(), s.telegram_chat_id.get_secret_value(), text, timeout)
