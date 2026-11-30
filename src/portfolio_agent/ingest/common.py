"""Parsing helpers shared by the ingest modules."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, Field

from portfolio_agent.models import Transaction, Warning_


class ParseResult(BaseModel):
    transactions: list[Transaction] = Field(default_factory=list)
    warnings: list[Warning_] = Field(default_factory=list)
    detected_format: str = ""


class ParseError(ValueError):
    """The file cannot be parsed at all (wrong file type, missing required columns)."""


_SYMBOLS = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "CHF": "CHF"}
_CODE_RE = re.compile(r"^([A-Z]{3})\s*(.*)$")


def parse_amount(raw: str | None) -> tuple[Decimal | None, str | None]:
    """Parse Revolut-style amounts into (value, currency).

    Handles 'USD 1,234.56', '$1,234.56', '-$0.12', '$-0.12', '€12.30', '1234.5', '12,34',
    and an empty string, which gives (None, None).
    """
    if raw is None:
        return None, None
    s = raw.strip().replace(" ", " ")
    if not s:
        return None, None

    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1].strip()
    if s.startswith("-"):
        negative, s = True, s[1:].strip()

    currency: str | None = None
    for sym in sorted(_SYMBOLS, key=len, reverse=True):
        if s.startswith(sym):
            currency, s = _SYMBOLS[sym], s[len(sym):].strip()
            break
    else:
        m = _CODE_RE.match(s)
        if m:
            currency, s = m.group(1), m.group(2).strip()
        elif s[-3:].isalpha() and s[-3:].isupper():  # '12.34 USD'
            currency, s = s[-3:], s[:-3].strip()

    if s.startswith("-"):
        negative, s = True, s[1:].strip()

    # Separators: '1,234.56' → thousands comma; '12,34' (no dot, 1–2 decimals) → decimal comma.
    if "," in s and "." not in s and re.fullmatch(r"\d+,\d{1,2}", s):
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    s = s.replace(" ", "")
    if not s:
        return None, currency
    try:
        value = Decimal(s)
    except InvalidOperation as exc:
        raise ValueError(f"Cannot parse amount: {raw!r}") from exc
    return (-value if negative else value), currency


def parse_decimal(raw: str | None) -> Decimal | None:
    value, _ = parse_amount(raw)
    return value


_DATE_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y",
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%Y",
    "%Y-%m-%d",
)


def parse_timestamp(raw: str | date | datetime) -> datetime:
    """Parse ISO-8601 (with or without Z or an offset) or common day-first formats into aware UTC."""
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, date):
        dt = datetime(raw.year, raw.month, raw.day)
    else:
        s = raw.strip()
        dt = None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            for fmt in _DATE_FORMATS:
                try:
                    dt = datetime.strptime(s, fmt)
                    break
                except ValueError:
                    continue
        if dt is None:
            raise ValueError(f"Unrecognised date: {raw!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)
