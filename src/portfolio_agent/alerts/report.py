"""Daily and weekly full Markdown reports built from an Assessment and the recommendations. Facts first."""

from __future__ import annotations

from portfolio_agent import DISCLAIMER
from portfolio_agent.analytics.technicals import period_return
from portfolio_agent.assessment import Assessment
from portfolio_agent.reco.engine import Recommendation


def _pct(v: float | None, signed: bool = True) -> str:
    return "n/a" if v is None else (f"{v * 100:+.1f}%" if signed else f"{v * 100:.1f}%")


def _money(v, base: str) -> str:
    return "n/a" if v is None else f"{float(v):,.2f} {base}"


def build_report(a: Assessment, recs: list[Recommendation], weekly: bool = False) -> str:
    base, v = a.base_currency, a.valuation
    kind = "Weekly review" if weekly else "Daily briefing"
    L = [f"# {kind} — {a.generated_at:%Y-%m-%d}", "", f"_Generated {a.generated_at:%Y-%m-%d %H:%M} UTC_", ""]

    L += ["## Portfolio", "",
          f"- Total value: {_money(v.total_value_base, base)} (invested {_money(v.invested_value_base, base)}, "
          f"cash {_money(v.cash_base, base)})",
          f"- Unrealised P&L: {_money(v.unrealised_pnl_base, base)}; realised: {_money(v.realised_pnl_base, base)}; "
          f"dividends: {_money(v.dividends_base, base)}", ""]

    if a.macro:
        L += ["## Markets", "", "| Index | Last | 1D | As of |", "|---|---|---|---|"]
        for m in a.macro:
            L.append(f"| {m.label} | {'n/a' if m.value is None else f'{m.value:,.2f}'} | {_pct(m.change_1d)} | "
                     f"{m.as_of:%Y-%m-%d}{' STALE' if m.stale else ''} |" if m.as_of else
                     f"| {m.label} | n/a | n/a | n/a |")
        L.append("")

    L += ["## Holdings", "", "| Ticker | Value | Weight | 1D | " + ("1W | " if weekly else "") + "vs cost |",
          "|---|---|---|---|" + ("---|" if weekly else "") + "---|"]
    for p in v.positions:
        h = a.histories.get(p.ticker)
        c = h.bars["close"].dropna() if h is not None else None
        d1 = float(c.iloc[-1] / c.iloc[-2] - 1) if c is not None and len(c) > 1 else None
        row = (f"| {p.ticker} | {_money(p.market_value_base, base)} | "
               f"{_pct(float(p.weight) if p.weight is not None else None, False)} | {_pct(d1)} | ")
        if weekly:
            row += f"{_pct(period_return(c, 7) if c is not None else None)} | "
        vs = float(p.unrealised_pnl_local / p.cost_basis_local) if p.unrealised_pnl_local is not None and p.cost_basis_local > 0 else None
        L.append(row + f"{_pct(vs)} |")
    L.append("")

    reviewed = [r for r in recs if r.action]
    acting = [r for r in reviewed if r.action != "Hold"]
    L += ["## Decisions", ""]
    if not acting:
        L += ["No action needed." + (" Reviewed holdings: " + ", ".join(f"{r.ticker} (Hold, thesis "
              f"{r.review['thesis_status']})" for r in reviewed if r.review) + "." if reviewed else ""), ""]
    for r in acting:
        rv = r.review
        L += [f"### {r.ticker}: {r.action} ({r.confidence} confidence, thesis {rv['thesis_status']})", "",
              f"- Why: {rv['action_rationale']['text']} [{', '.join(rv['action_rationale']['cites'])}]",
              f"- Counter-argument: {rv['counter_argument']['text']}",
              f"- Sizing: {rv['sizing_logic']}", ""]
    holds = [r for r in reviewed if r.action == "Hold"]
    if holds:
        L += ["### Holds", ""] + [f"- **{r.ticker}** (thesis {r.review['thesis_status'] if r.review else 'n/a'}): "
                                  f"{r.summary}" for r in holds] + [""]

    flagged = [r for r in recs if r.needs_review and not r.action]
    if flagged:
        L += ["## Flagged for review (not yet reviewed)", ""] + [f"- **{r.ticker}**: {r.summary}" for r in flagged] + [""]
    notes = [(r.ticker, n) for r in recs for n in r.notes]
    if notes:
        L += ["## Guardrail notes (not triggers)", ""] + [f"- {t}: {n}" for t, n in notes] + [""]

    tax = [(r.ticker, n) for r in recs for n in r.facts.tax_notes]
    if tax:
        L += ["## Tax-relevant notes (flags only, not tax advice)", ""] + [f"- {t}: {n}" for t, n in tax] + [""]

    if weekly and a.risk:
        k = a.risk
        L += ["## Risk (simulated on today's holdings, past year)", "",
              f"- Volatility (annualised): {_pct(k.volatility_ann, False)}; max drawdown: {_pct(k.max_drawdown)}",
              f"- Sharpe: {'n/a' if k.sharpe is None else f'{k.sharpe:.2f}'} (risk-free {_pct(k.risk_free_rate, False)}); "
              f"beta vs {a.benchmark}: {'n/a' if k.beta is None else f'{k.beta:.2f}'}", ""]

    gaps = [f"{r.ticker}: {g}" for r in recs for g in r.data_gaps] + a.issues
    if gaps:
        L += ["## Data issues", ""] + [f"- {g}" for g in dict.fromkeys(gaps)] + [""]
    L += ["---", f"_{DISCLAIMER}_", ""]
    return "\n".join(L)
