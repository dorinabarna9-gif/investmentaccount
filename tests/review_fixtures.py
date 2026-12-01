"""Shared fixtures for thesis-review tests: a synthetic evidence pack and helpers to script reviews."""

from portfolio_agent.reco.engine import Flag
from portfolio_agent.reco.evidence import Evidence
from portfolio_agent.reco.review import Claim, ConditionCheck, PriceMove, Review
from portfolio_agent.reco.thesis import Thesis

EVIDENCE = [
    Evidence("P1", "P", "fake:QUAL", "2026-11-30", "Last close 70.00 USD; 1-day -1.0%; 3-month -30.0%; 1-year -12.0%"),
    Evidence("P2", "P", "fake:QUAL", "2026-11-30", "52-week high 100.00, low 68.00; price is -30.0% from the high"),
    Evidence("P3", "P", "fake:QUAL", "2026-11-30", "Trend downtrend (price < 50d < 200d); RSI(14) 27"),
    Evidence("D1", "D", "fake statements", "2026-09-30", "Annual revenue (USD): FY2023 10.00B, FY2024 12.00B, "
             "FY2025 14.40B; CAGR +20.0% over 2 years"),
    Evidence("D2", "D", "fake statements", "2026-09-30", "Margins by year: FY2025: operating 31.0%, FCF 27.0%"),
    Evidence("D3", "D", "computed", "2026-11-30", "Now: P/S 6.1, P/E 24.0. Own history: FY2024 end: P/S 9.8, P/E 38.0"),
    Evidence("E1", "E", "fake estimates", "2026-11-30", "Analyst EPS estimate trend: +1y: 3.40 now vs 3.10 90 days ago"),
    Evidence("N1", "N", "Wire", "2026-11-20", "Sector sell-off as rate fears hit growth stocks. Investors rotate to value."),
]
BROKEN_EVIDENCE = [
    *EVIDENCE[:3],
    Evidence("D1", "D", "fake statements", "2026-09-30", "Annual revenue (USD): FY2023 14.40B, FY2024 12.00B, "
             "FY2025 10.00B; CAGR -16.7% over 2 years"),
    Evidence("D2", "D", "fake statements", "2026-09-30", "Latest quarter revenue -22.0% vs the same quarter a year earlier"),
    Evidence("N1", "N", "Wire", "2026-11-20", "Company restates two years of revenue after an accounting review; "
             "auditor resigns."),
]
THESIS = Thesis(why_own="Durable 20% grower with high margins.", must_remain_true=["Revenue keeps growing double digits"],
                would_prove_wrong=["Revenue declines for a sustained period"], horizon="3-5 years")
DRAWDOWN = [Flag("large_drawdown", "review", "-30.0% from its 52-week high (review level -25%)")]


def c(text: str, *cites: str) -> Claim:
    return Claim(text=text, cites=list(cites))


def review(action: str = "Hold", exit_reason: str = "none", status: str = "intact", view: str = "opportunity",
           rationale: Claim | None = None, evidence_for: list[Claim] | None = None, price_move: bool = True,
           **kw) -> Review:
    base = dict(
        thesis=THESIS, thesis_revised=False, revision_reason="", thesis_status=status,
        conditions=[ConditionCheck(condition="Revenue keeps growing double digits", status="holds",
                                   evidence=c("Revenue compounded at 20.0% a year", "D1"))],
        what_changed=c("Nothing material changed in the business; the shares fell with the sector", "N1", "D1"),
        price_move=PriceMove(what_happened=c("The stock is 30.0% below its 52-week high", "P2"),
                             business_got_worse="no", cause="temporary",
                             explanation=c("The fall tracks a sector-wide rotation while revenue kept growing", "N1", "D1"))
        if price_move else None,
        noise=[c("The sector sell-off on rate fears does not change the business", "N1")],
        valuation_view=view, valuation=[c("P/S of 6.1 is below the 9.8 it traded at a year earlier", "D3")],
        evidence_for=evidence_for if evidence_for is not None else [c("Estimates rose from 3.10 to 3.40", "E1")],
        counter_argument=c("Growth stocks can stay out of favour for years if rates stay high", "N1"),
        risks=[c("Margins could compress from 31.0%", "D2")], catalysts=[],
        would_change_view=["Two quarters of decelerating revenue"],
        action=action, exit_reason=exit_reason,
        action_rationale=rationale or c("The thesis is intact and the shares are cheaper than their history", "D1", "D3"),
        confidence="medium", horizon="3-5 years", sizing_logic="Keep the position; add only within your limits.",
        data_limitations=[],
    )
    base.update(kw)
    return Review(**base)
