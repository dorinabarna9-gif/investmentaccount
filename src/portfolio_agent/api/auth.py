"""Single-user password auth: the password (APP_PASSWORD) is exchanged for a signed token that expires.

Tokens are HMAC-signed with APP_SECRET (or a random per-process secret, which logs everyone out on restart).
No user table, no cookies on the API: the UI sends `Authorization: Bearer <token>`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time

from fastapi import Header, HTTPException

TOKEN_HOURS = 12
_RUNTIME_SECRET = secrets.token_bytes(32)


def _secret() -> bytes:
    s = os.environ.get("APP_SECRET")
    return s.encode() if s else _RUNTIME_SECRET


def password_configured() -> bool:
    return bool(os.environ.get("APP_PASSWORD"))


def check_password(given: str) -> bool:
    expected = os.environ.get("APP_PASSWORD")
    if not expected:
        return False
    return hmac.compare_digest(hashlib.sha256(given.encode()).digest(), hashlib.sha256(expected.encode()).digest())


def issue_token(now: float | None = None) -> str:
    exp = int((now or time.time()) + TOKEN_HOURS * 3600)
    payload = str(exp).encode()
    sig = hmac.new(_secret(), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(payload).decode() + "." + base64.urlsafe_b64encode(sig).decode()


def verify_token(token: str, now: float | None = None) -> bool:
    try:
        p, s = token.split(".", 1)
        payload, sig = base64.urlsafe_b64decode(p), base64.urlsafe_b64decode(s)
    except (ValueError, TypeError):
        return False
    if not hmac.compare_digest(sig, hmac.new(_secret(), payload, hashlib.sha256).digest()):
        return False
    try:
        return int(payload) > (now or time.time())
    except ValueError:
        return False


def require_auth(authorization: str | None = Header(default=None)) -> None:
    if not authorization or not authorization.startswith("Bearer ") or not verify_token(authorization[7:]):
        raise HTTPException(status_code=401, detail="Not signed in", headers={"WWW-Authenticate": "Bearer"})
