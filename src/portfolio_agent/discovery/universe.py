"""Stage 1: the universe of names discovery looks at.

The primary source is the market data provider's screener (US and European listings above a size floor). When the
screener is unavailable, a committed seed list of large US and European companies is used instead, so a run still
works. Either way the result is a plain list of provider symbols; everything about a name is checked later from its
own profile, never trusted from the screener.
"""

from __future__ import annotations

from dataclasses import dataclass

from portfolio_agent.providers.base import DataUnavailable

# Yahoo region codes per profile market. Countries (from the company profile) are checked again in stage 2.
REGIONS = {
    "US": ["us"],
    "Europe": ["de", "fr", "nl", "gb", "ch", "it", "es", "se", "dk", "fi", "no", "be", "ie", "at", "pt"],
}
COUNTRIES = {
    "US": {"United States"},
    "Europe": {"Germany", "France", "Netherlands", "Ireland", "United Kingdom", "Switzerland", "Italy", "Spain",
               "Sweden", "Denmark", "Finland", "Norway", "Belgium", "Austria", "Portugal", "Luxembourg"},
}

# Profile theme → (provider sectors, industry keywords). A name fits a theme when its sector is listed, or its
# industry contains one of the keywords (case-insensitive). Keys match services.settings.THEMES.
THEMES: dict[str, tuple[set[str], tuple[str, ...]]] = {
    "technology_ai": ({"Technology", "Communication Services"}, ("semiconductor", "software", "internet",
                                                                 "information technology", "computer")),
    "healthcare": ({"Healthcare"}, ("drug", "medical", "biotech", "diagnostic", "health")),
    "semiconductors": (set(), ("semiconductor",)),
    "software": (set(), ("software",)),
    "cybersecurity": (set(), ("software - infrastructure", "security")),
    "clean_energy": (set(), ("solar", "renewable", "utilities - renewable", "electrical equipment")),
    "financials": ({"Financial Services"}, ()),
    "consumer": ({"Consumer Cyclical", "Consumer Defensive"}, ()),
    "industrials": ({"Industrials"}, ()),
    "defence": (set(), ("aerospace", "defense")),
    "infrastructure": (set(), ("engineering", "construction", "infrastructure", "utilities")),
    "biotech": (set(), ("biotech",)),
}

# Fallback universe: large, established US and European companies across sectors (Yahoo symbols). Not a
# recommendation list: every name still has to pass the profile filters and the scoring.
SEED_US = """
AAPL MSFT NVDA GOOGL AMZN META AVGO ORCL CRM ADBE AMD QCOM TXN INTU NOW AMAT LRCX KLAC ADI SNPS CDNS PANW CRWD FTNT
ANET MU IBM CSCO ACN NFLX V MA SPGI MCO MSCI ICE CME BLK JPM AXP UNH LLY JNJ ABBV MRK PFE TMO DHR ABT ISRG SYK BSX
MDT VRTX REGN AMGN GILD ZTS IDXX EW DXCM ELV CI HCA IQV A WAT MTD RMD COST WMT PG KO PEP MCD SBUX NKE HD LOW TJX
BKNG CMG ORLY AZO LIN SHW ECL HON GE CAT DE ETN PH ROP ADP PAYX CTAS WM RSG UNP CSX ODFL CPRT FAST GWW TT LMT RTX
NOC GD XOM CVX NEE BRK-B DDOG SNOW NET MDB ZS PLTR TEAM WDAY ADSK VEEV FICO VRSK MPWR UBER TTD
""".split()
SEED_EUROPE = """
ASML.AS SAP.DE NOVO-B.CO MC.PA OR.PA RMS.PA AIR.PA SU.PA SIE.DE ALV.DE DTE.DE MUV2.DE IFX.DE RHM.DE ADS.DE
NESN.SW ROG.SW NOVN.SW UBSG.SW ZURN.SW LONN.SW SIKA.SW GIVN.SW AZN.L GSK.L ULVR.L REL.L LSEG.L RR.L BA.L HSBA.L
SHEL.L DGE.L EXPN.L CPG.L SN.L AD.AS PRX.AS WKL.AS ADYEN.AS BESI.AS ASM.AS INGA.AS SAN.PA EL.PA DG.PA SAF.PA
CAP.PA DSY.PA HO.PA ITX.MC IBE.MC ENEL.MI RACE.MI ATCO-A.ST INVE-B.ST VOLV-B.ST HEXA-B.ST EVO.ST DSV.CO
COLO-B.CO GMAB.CO CARL-B.CO KNEBV.HE NOKIA.HE DNB.OL EQNR.OL MBG.DE BMW.DE DHL.DE BAS.DE BAYN.DE SY1.DE MRK.DE
SHL.DE ARGX.BR UCB.BR KBC.BR ABI.BR
""".split()


@dataclass
class Universe:
    symbols: list[str]
    source: str                 # "screener" or "seed list"
    notes: list[str]


def regions_for(markets: list[str]) -> list[str]:
    out: list[str] = []
    for m in markets:
        out += REGIONS.get(m, [])
    return out


def theme_of(sector: str | None, industry: str | None, themes: list[str]) -> str | None:
    """The first of `themes` that this sector / industry fits, or None."""
    ind = (industry or "").casefold()
    for t in themes:
        sectors, words = THEMES.get(t, (set(), ()))
        if (sector and sector in sectors) or any(w in ind for w in words):
            return t
    return None


def build_universe(provider, markets: list[str], min_market_cap_eur: float, size: int,
                   exclude: set[str] = frozenset()) -> Universe:
    """Screener first (one coarse query per market), seed list when it fails. Held symbols are left out."""
    notes: list[str] = []
    symbols: list[str] = []
    screen = getattr(provider, "screen", None)
    if screen is not None:
        per_market = max(1, size // max(1, len(markets)))
        for m in markets:
            regions = REGIONS.get(m)
            if not regions:
                notes.append(f"market {m!r} has no screener regions; skipped")
                continue
            try:
                # Half the EUR floor: the screener's market cap is in listing currency, so this only pre-filters.
                rows = screen(regions, min_market_cap_eur * 0.5, None, per_market)
            except DataUnavailable as exc:
                notes.append(f"screener unavailable for {m} ({exc}); using the seed list")
                symbols = []
                break
            symbols += [r["symbol"] for r in rows if (r.get("quote_type") or "EQUITY") == "EQUITY"]
        if symbols:
            return Universe(_dedupe(symbols, exclude)[:size], "screener", notes)
    else:
        notes.append("the market data provider has no screener; using the seed list")
    seed = (SEED_US if "US" in markets else []) + (SEED_EUROPE if "Europe" in markets else [])
    return Universe(_dedupe(seed, exclude)[:size], "seed list", notes)


def _dedupe(symbols: list[str], exclude: set[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    ex = {s.upper() for s in exclude}
    for s in symbols:
        u = s.upper()
        if u in seen or u in ex:
            continue
        seen.add(u)
        out.append(s)
    return out
