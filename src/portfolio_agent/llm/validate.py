"""Check a model-written summary against the evidence it was given.

The rule behind the whole project: *never state numbers that were not fetched.* A point is valid only if
(1) it cites at least one item id, (2) every cited id exists, and (3) every number it states appears in
a cited item's text. Anything else is rejected, not shown.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from portfolio_agent.news.models import NewsItem

_NUM = re.compile(r"(?<![A-Za-z0-9])[$€£]?(\d[\d,]*(?:\.\d+)?)")
_WORD_NUMS = {"one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"}  # not checked


def numbers_in(text: str) -> set[str]:
    """Numeric tokens normalised for comparison: '1,234.50' → '1234.5', '$5' → '5', '5%' → '5'."""
    out = set()
    for m in _NUM.finditer(text):
        n = m.group(1).replace(",", "")
        if "." in n:
            n = n.rstrip("0").rstrip(".")
        out.add(n)
    return out


def validate_point(text: str, cites: list[str], items: Mapping[str, NewsItem]) -> list[str]:
    errs = []
    if not cites:
        return [f"no citation: {text[:60]!r}"]
    unknown = [c for c in cites if c not in items]
    if unknown:
        errs.append(f"unknown citation id(s) {unknown} (valid: {sorted(items)})")
        return errs
    evidence: set[str] = set()
    for c in cites:
        evidence |= numbers_in(items[c].text)
    missing = sorted(numbers_in(text) - evidence)
    if missing:
        errs.append(f"number(s) {missing} not found in cited item(s) {cites}: {text[:70]!r}")
    return errs
