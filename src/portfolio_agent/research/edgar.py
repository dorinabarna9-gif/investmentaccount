"""SEC EDGAR collector (tier 1): filing index, 8-K events, XBRL financial facts, Form 4 insider trades.

SEC requires every request to declare who is asking (`SEC_USER_AGENT` = "name contact-email"); without it the
collector does nothing and says so. Requests are rate-limited and cached via PoliteHttp; filed documents never
change, so they are cached permanently.
"""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date

from portfolio_agent.research.http import PoliteHttp, SourceUnavailable

SEC_DATA = "https://data.sec.gov"
SEC_WWW = "https://www.sec.gov"

ITEMS_8K = {
    "1.01": "entry into a material agreement", "1.02": "termination of a material agreement", "1.03": "bankruptcy",
    "1.05": "material cybersecurity incident", "2.01": "completed acquisition or disposal",
    "2.02": "results of operations (earnings release)", "2.03": "new direct financial obligation",
    "2.05": "exit or restructuring costs", "2.06": "material impairment", "3.01": "delisting notice",
    "3.02": "unregistered sale of equity", "4.01": "change of auditor",
    "4.02": "non-reliance on previously issued financial statements (restatement)", "5.01": "change in control",
    "5.02": "departure or appointment of directors or officers", "5.03": "charter or bylaw amendment",
    "5.07": "shareholder vote results", "7.01": "Regulation FD disclosure", "8.01": "other events",
    "9.01": "financial statements and exhibits",
}
# Items whose text is worth reading for a long-term thesis.
READ_8K = {"1.03", "1.05", "2.05", "2.06", "3.01", "4.01", "4.02", "5.01", "5.02", "2.01", "1.01"}

CONCEPTS: dict[str, list[str]] = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "eps_diluted": ["EarningsPerShareDiluted"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "buybacks": ["PaymentsForRepurchaseOfCommonStock"],
    "stock_comp": ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "short_term_investments": ["MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
                               "ShortTermInvestments", "AvailableForSaleSecuritiesDebtSecurities"],
    "total_debt": ["LongTermDebt", "LongTermDebtNoncurrent"],
    "equity": ["StockholdersEquity"],
    "diluted_shares": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
}


@dataclass
class Filing:
    form: str
    filed: date
    report_date: date | None
    items: list[str]
    accession: str
    primary_doc: str
    cik: int

    @property
    def folder(self) -> str:
        return f"{SEC_WWW}/Archives/edgar/data/{self.cik}/{self.accession.replace('-', '')}"

    @property
    def url(self) -> str:
        return f"{self.folder}/{self.primary_doc}"


@dataclass
class Fact:
    end: date
    start: date | None
    value: float
    form: str
    filed: date
    accession: str
    concept: str = ""


@dataclass
class XbrlFacts:
    entity: str
    annual: dict[str, list[Fact]] = field(default_factory=dict)      # fiscal-year values, oldest first
    quarterly: dict[str, list[Fact]] = field(default_factory=dict)   # discrete ~3-month values
    instant: dict[str, list[Fact]] = field(default_factory=dict)     # balance-sheet values
    concept_used: dict[str, str] = field(default_factory=dict)


@dataclass
class InsiderTrade:
    owner: str
    role: str
    code: str               # P open-market purchase, S open-market sale
    day: date
    shares: float
    price: float | None
    planned: bool           # executed under a Rule 10b5-1 trading plan
    url: str

    @property
    def value(self) -> float:
        return self.shares * (self.price or 0.0)


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s[:10]) if s else None


def html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|ix:header)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", raw)
    txt = html.unescape(re.sub(r"<[^>]+>", " ", raw)).replace("\xa0", " ")
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r" *\n *", "\n", txt)
    return re.sub(r"\n{2,}", "\n", txt).strip()


def _bucket_facts(vals: list[dict], concept: str) -> tuple[dict, dict, dict]:
    ann: dict[date, Fact] = {}
    qtr: dict[date, Fact] = {}
    inst: dict[date, Fact] = {}
    for v in vals:
        f = Fact(_d(v["end"]), _d(v.get("start")), float(v["val"]), v.get("form", ""), _d(v["filed"]), v["accn"], concept)
        if f.start is None:
            bucket = inst
        else:
            days = (f.end - f.start).days
            if 330 <= days <= 400 and f.form.startswith(("10-K", "20-F")):
                bucket = ann
            elif 80 <= days <= 100:
                bucket = qtr
            else:
                continue
        prev = bucket.get(f.end)
        if prev is None or f.filed > prev.filed:  # later filings restate earlier ones
            bucket[f.end] = f
    return ann, qtr, inst


def parse_facts(data: dict) -> XbrlFacts:
    """Per metric, merge the alternative concepts by period end; the first-listed concept wins on the same date.
    Each value keeps the concept it was read from, so disagreements can be traced."""
    gaap = data.get("facts", {}).get("us-gaap", {})
    out = XbrlFacts(entity=data.get("entityName", ""))
    for metric, names in CONCEPTS.items():
        merged: list[dict[date, Fact]] = [{}, {}, {}]
        for n in reversed(names):  # lower priority first, so higher priority overwrites
            units = gaap.get(n, {}).get("units", {})
            if not units:
                continue
            for i, bucket in enumerate(_bucket_facts(next(iter(units.values())), n)):
                merged[i].update(bucket)
        for target, src in zip((out.annual, out.quarterly, out.instant), merged, strict=True):
            if src:
                target[metric] = [src[k] for k in sorted(src)]
        used = {f.concept for b in merged for f in b.values()}
        if used:
            out.concept_used[metric] = ", ".join(sorted(used))
    return out


def parse_form4(xml_text: str, url: str) -> list[InsiderTrade]:
    root = ET.fromstring(xml_text)
    owner = root.findtext(".//reportingOwner/reportingOwnerId/rptOwnerName", "").strip()
    rel = root.find(".//reportingOwner/reportingOwnerRelationship")
    role = ""
    if rel is not None:
        title = rel.findtext("officerTitle", "").strip()
        bits = [title] if title else []
        if rel.findtext("isDirector", "").strip() in ("1", "true"):
            bits.append("Director")
        if rel.findtext("isTenPercentOwner", "").strip() in ("1", "true"):
            bits.append("10% owner")
        role = ", ".join(bits) or ("Officer" if rel.findtext("isOfficer", "").strip() in ("1", "true") else "")
    plan_flag = root.findtext("aff10b5One", "").strip() in ("1", "true")
    footnotes = " ".join((fn.text or "") for fn in root.iter("footnote")).lower()
    plan = plan_flag or "10b5-1" in footnotes
    trades = []
    for t in root.iter("nonDerivativeTransaction"):
        code = t.findtext("transactionCoding/transactionCode", "").strip()
        if code not in ("P", "S"):
            continue
        shares = t.findtext("transactionAmounts/transactionShares/value")
        price = t.findtext("transactionAmounts/transactionPricePerShare/value")
        day = t.findtext("transactionDate/value")
        if not shares or not day:
            continue
        trades.append(InsiderTrade(owner, role, code, _d(day), float(shares), float(price) if price else None,
                                   plan, url))
    return trades


class Edgar:
    def __init__(self, http: PoliteHttp, user_agent: str | None):
        self.http = http
        self.user_agent = user_agent

    def _get(self, url: str, ttl="default"):
        if not self.user_agent:
            raise SourceUnavailable("SEC_USER_AGENT is not set (SEC requires a declared name and contact email)")
        return self.http.get("sec_edgar", url, headers={"User-Agent": self.user_agent}, ttl_hours=ttl)

    def cik(self, ticker: str) -> int:
        data = json.loads(self._get(f"{SEC_WWW}/files/company_tickers.json", ttl=168).text())
        want = ticker.upper().replace(".", "-")
        for row in data.values():
            if row["ticker"].upper() == want:
                return int(row["cik_str"])
        raise SourceUnavailable(f"{ticker}: not an SEC registrant (no CIK); use IR pages for non-US companies")

    def filings(self, cik: int) -> list[Filing]:
        d = json.loads(self._get(f"{SEC_DATA}/submissions/CIK{cik:010d}.json").text())
        r = d["filings"]["recent"]
        return [Filing(r["form"][i], _d(r["filingDate"][i]), _d(r["reportDate"][i] or None),
                       [x for x in (r["items"][i] or "").split(",") if x], r["accessionNumber"][i],
                       r["primaryDocument"][i], cik) for i in range(len(r["form"]))]

    def facts(self, cik: int) -> XbrlFacts:
        return parse_facts(json.loads(self._get(f"{SEC_DATA}/api/xbrl/companyfacts/CIK{cik:010d}.json").text()))

    def document_text(self, f: Filing) -> str:
        return html_to_text(self._get(f.url, ttl=None).text())

    def exhibit_text(self, f: Filing, prefix: str = "ex99") -> tuple[str, str] | None:
        """Text and URL of the first exhibit whose file name starts with `prefix` (e.g. the earnings release)."""
        idx = json.loads(self._get(f"{f.folder}/index.json", ttl=None).text())
        for item in idx.get("directory", {}).get("item", []):
            name = item.get("name", "")
            if re.search(rf"{prefix}", name.lower()) and name.lower().endswith((".htm", ".html", ".txt")):
                url = f"{f.folder}/{name}"
                return html_to_text(self._get(url, ttl=None).text()), url
        return None

    def insider_trades(self, filings: list[Filing], since: date, max_forms: int = 40) -> list[InsiderTrade]:
        trades: list[InsiderTrade] = []
        recent = [f for f in filings if f.form == "4" and f.filed >= since][:max_forms]
        for f in recent:
            raw_name = f.primary_doc.split("/")[-1]  # strip the xsl rendering folder to get the source XML
            url = f"{f.folder}/{raw_name}"
            try:
                trades += parse_form4(self._get(url, ttl=None).text(), url)
            except (SourceUnavailable, ET.ParseError):
                continue
        return trades


def section(text: str, start_pattern: str, length: int = 1800) -> str:
    m = re.search(start_pattern, text, flags=re.IGNORECASE)
    return text[m.start(): m.start() + length].strip() if m else ""

