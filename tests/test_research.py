"""Stage 0+1: source registry, polite HTTP layer and the SEC EDGAR collector, all offline."""

import io
import json
import urllib.error
from datetime import date
from pathlib import Path

import pytest

from portfolio_agent.cache.store import Store
from portfolio_agent.reco.service import is_sec_filer
from portfolio_agent.research.edgar import (
    Edgar,
    Filing,
    html_to_text,
    parse_facts,
    parse_form4,
)
from portfolio_agent.research.edgar_evidence import (
    _F,
    edgar_evidence,
    facts_evidence,
    filings_evidence,
    insider_evidence,
)
from portfolio_agent.research.http import PoliteHttp, SourceUnavailable
from portfolio_agent.research.registry import Registry, load_registry

FIX = Path(__file__).parent / "fixtures" / "sec"
ROOT = Path(__file__).parent.parent


def test_shipped_registry_loads_and_tiers_publishers() -> None:
    reg = load_registry(ROOT / "sources.yaml")
    assert reg.get("sec_edgar").tier == 1 and reg.get("yfinance").tier == 2
    assert reg.publisher_tier("https://www.reuters.com/markets/x") == 2
    assert reg.publisher_tier("https://seekingalpha.com/article/1") == 3
    assert reg.publisher_tier("https://www.businesswire.com/news/1") == 1
    assert reg.publisher_tier("https://unknown-blog.example/post") == 3


def test_registry_reports_missing_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    monkeypatch.chdir(ROOT / "tests")  # no .env here
    reg = Registry.model_validate({"sources": {"fred": {"type": "macro", "tier": 1, "key_env": "FRED_API_KEY"}}})
    assert reg.missing("fred") == ["FRED_API_KEY"]
    monkeypatch.setenv("FRED_API_KEY", "x")
    assert reg.missing("fred") == []


class FakeResp(io.BytesIO):
    headers: dict = {}  # noqa: RUF012

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _reg() -> Registry:
    return Registry.model_validate({"sources": {"s": {"type": "t", "tier": 1, "rate_limit_per_sec": 2,
                                                      "cache_ttl_hours": 1}}})


def test_http_rate_limit_cache_and_stale_fallback() -> None:
    calls, sleeps, clock = [], [], [0.0]

    def opener(req, timeout):
        calls.append((req.full_url, req.get_header("User-agent")))
        if "fail" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 503, "x", None, None)
        return FakeResp(b"body:" + req.full_url.encode())

    http = PoliteHttp(Store(":memory:"), _reg(), opener=opener, sleep=lambda s: sleeps.append(s), clock=lambda: clock[0])
    assert http.get("s", "https://x/1", headers={"User-Agent": "me x@y"}).text() == "body:https://x/1"
    http.get("s", "https://x/2")
    assert sleeps == [0.5]  # 2 requests/second → wait half a second between calls
    r = http.get("s", "https://x/1")
    assert r.from_cache and len(calls) == 2  # cached within TTL
    assert calls[0][1] == "me x@y"
    with pytest.raises(SourceUnavailable):
        http.get("s", "https://x/fail")
    # an expired entry whose refresh fails is served stale
    http.store.conn.execute("UPDATE http_cache SET fetched_at='2000-01-01T00:00:00+00:00' WHERE url='https://x/2'")
    http.store.conn.execute("UPDATE http_cache SET url='https://x/fail2' WHERE url='https://x/2'")
    stale = http.get("s", "https://x/fail2")
    assert stale.stale and stale.text() == "body:https://x/2"


def test_xbrl_facts_from_recorded_nvda_data() -> None:
    fx = parse_facts(json.loads((FIX / "nvda_companyfacts_trimmed.json").read_text()))
    rev = {f.end: f.value for f in fx.annual["revenue"]}
    assert rev[date(2026, 1, 25)] == 215_938_000_000 and rev[date(2025, 1, 26)] == 130_497_000_000
    q = fx.quarterly["revenue"][-1]
    assert (q.end, q.value, q.form) == (date(2026, 7, 26), 96_221_000_000, "10-Q")
    pk = _F()
    facts_evidence(pk, fx, fx.entity)
    text = " | ".join(e.text for e in pk.items)
    assert "215.94B" in text and "+105.9% vs the quarter ended 2025-07-27" in text
    assert "XBRL LongTermDebt" in text  # the concept behind each balance-sheet figure is named
    assert "Diluted share count in the latest 10-K" in text and "+867" not in text  # no split artefacts
    assert all(e.tier == 1 and e.kind == "F" for e in pk.items)


FORM4 = """<?xml version="1.0"?><ownershipDocument>
<aff10b5One>{plan}</aff10b5One>
<reportingOwner><reportingOwnerId><rptOwnerName>Doe Jane</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>0</isDirector><isOfficer>1</isOfficer><officerTitle>CFO</officerTitle>
</reportingOwnerRelationship></reportingOwner>
<nonDerivativeTable>
<nonDerivativeTransaction><transactionDate><value>2026-11-20</value></transactionDate>
<transactionCoding><transactionCode>S</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>1000</value></transactionShares>
<transactionPricePerShare><value>150.5</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction>
<nonDerivativeTransaction><transactionDate><value>2026-11-20</value></transactionDate>
<transactionCoding><transactionCode>M</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>5000</value></transactionShares></transactionAmounts></nonDerivativeTransaction>
</nonDerivativeTable></ownershipDocument>"""


def test_form4_parsing_and_insider_summary() -> None:
    planned = parse_form4(FORM4.format(plan="1"), "u1")
    assert len(planned) == 1 and planned[0].planned and planned[0].role == "CFO" and planned[0].value == 150_500
    discretionary = parse_form4(FORM4.format(plan="0").replace("Doe Jane", "Roe Rick"), "u2")
    assert not discretionary[0].planned
    pk = _F()
    insider_evidence(pk, planned + discretionary, date(2026, 12, 1), [])
    t = pk.items[0].text
    assert "2 open-market sales (301,000.00 USD), of which 1 under pre-arranged Rule 10b5-1 plans" in t
    assert "Roe Rick (CFO)" in t and "Doe Jane" not in t.split("sellers")[1]  # plan sales are not 'discretionary'


class FakeEdgar:
    def __init__(self, text: str = "", exhibit: str = ""):
        self.text, self.exhibit, self.read = text, exhibit, []

    def document_text(self, f):
        self.read.append(f.url)
        return self.text

    def exhibit_text(self, f, prefix="ex99"):
        return (self.exhibit, f.folder + "/ex99-1.htm") if self.exhibit else None


def _filing(form, filed, items, report=None):
    return Filing(form, date.fromisoformat(filed), date.fromisoformat(report) if report else None, items,
                  "0001045810-26-000099", "doc.htm", 1045810)


def test_8k_events_are_listed_and_material_ones_read() -> None:
    filings = [_filing("8-K", "2026-11-23", ["5.02", "9.01"]), _filing("8-K", "2026-11-17", ["2.02", "9.01"], "2026-11-17"),
               _filing("10-Q", "2026-08-26", [], "2026-07-26")]
    ed = FakeEdgar(text="Preamble. Item 5.02 Departure of Directors or Certain Officers. The CEO will retire on 2027-01-31.",
                   exhibit="NVIDIA Announces Financial Results for Third Quarter. Revenue of $110.0 billion.")
    pk, gaps = _F(), []
    filings_evidence(pk, ed, filings, date(2026, 8, 1), date(2026, 7, 26), gaps)
    texts = [e.text for e in pk.items]
    assert any("5.02 (departure or appointment of directors or officers)" in t for t in texts)
    assert any(t.startswith("8-K item 5.02") and "will retire" in t for t in texts)
    assert any("earnings release" in t and "110.0 billion" in t for t in texts)  # newer than the latest 10-Q
    assert all(e.url for e in pk.items if e.text.startswith("8-K item"))


def test_without_declared_identity_edgar_does_nothing() -> None:
    ed = Edgar(PoliteHttp(Store(":memory:"), load_registry(ROOT / "sources.yaml"),
                          opener=lambda *a, **k: pytest.fail("must not call SEC")), None)
    items, gaps = edgar_evidence(ed, "NVDA", date(2026, 12, 1))
    assert items == [] and "SEC_USER_AGENT is not set" in gaps[0]


def test_html_to_text_and_sec_filer_detection() -> None:
    assert html_to_text("<p>Item&nbsp;5.02</p><script>x()</script><div>CEO&amp;Chair</div>") == "Item 5.02\nCEO&Chair"
    assert is_sec_filer("NVDA", False) and is_sec_filer("BRK-B", False)
    assert not is_sec_filer("VUAA.DE", False) and not is_sec_filer("SPY", True)
