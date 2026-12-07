"""The daily briefing: a few plain bullets, nothing more. Deep dives live in `agent analyze`, `agent recommend` and the saved full report.

Layout (as set in the investor profile): market in one line, portfolio P&L, only news that touches a holding's
business, any drop alert, and "no action needed" when that is the honest summary. The text is plain so the same
string can be sent to Telegram later.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from portfolio_agent.alerts import DropAlert, render_alert_compact, render_alert_text
from portfolio_agent.assessment import Assessment
from portfolio_agent.llm.summarize import TickerNewsSummary
from portfolio_agent.news.models import NewsBundle, NewsItem
from portfolio_agent.reco.engine import Recommendation

# Headlines that usually touch a business rather than the share price. Used only when no model is available.
_MATERIAL = re.compile(
    r"\b(guidance|outlook|forecast|earnings|results|downgrad\w*|upgrad\w*|lawsuit|sues?|probe|"
    r"investigation|recall|ban|tariffs?|export|sanctions?|acquir\w+|acquisition|merger|buyback|ceo|cfo|"
    r"resign\w*|layoffs?|fda|approval|antitrust|regulat\w+|short[- ]seller|bankruptcy|fraud|"
    r"delay\w*|shortage)\b", re.IGNORECASE)
# Click-bait and explainer formats that name a keyword without reporting anything.
_FILLER = re.compile(r"^(is|are|should|does|do|will|why|how|what|here'?s|buy|3|5|7|10)\b|\?\s*(\(.*\))?$|"
                     r"\b(you'?d need|how many shares|before (its|the)|stock a buy)\b", re.IGNORECASE)
MAX_NEWS_LINES = 4


@dataclass
class NewsLine:
    ticker: str
    text: str
    ref: str  # "Source, date"
    from_model: bool


@dataclass
class Briefing:
    generated_at: datetime
    market: str
    portfolio: list[str]
    news: list[NewsLine]
    catalysts: list[str]
    alerts: list[DropAlert]
    notes: list[str] = field(default_factory=list)  # data issues worth knowing, kept short
    still_open: list[str] = field(default_factory=list)  # drops announced earlier, not repeated
    reviews: list[str] = field(default_factory=list)  # thesis-review flags and validated calls

    @property
    def action_needed(self) -> bool:
        return bool(self.alerts or self.reviews)


def market_line(a: Assessment) -> str:
    if not a.macro:
        return "Market: data unavailable"
    parts = []
    for m in a.macro:
        if m.value is None:
            continue
        if m.label == "VIX":
            parts.append(f"VIX {m.value:.1f}")
        elif m.label.startswith("EUR/USD"):
            parts.append(f"EUR/USD {m.value:.3f}")
        elif m.label.startswith("US 10Y"):
            parts.append(f"US 10Y {m.value:.2f}%")
        else:
            parts.append(f"{m.label} {m.change_1d:+.1%}" if m.change_1d is not None else m.label)
    stale = any(m.stale for m in a.macro)
    return "Market: " + ", ".join(parts) + (" (some data stale)" if stale else "")


def day_moves(a: Assessment) -> dict[str, tuple[float, float]]:
    """ticker -> (today's change in base currency, today's price return). Price move only, FX ignored."""
    day: dict[str, tuple[float, float]] = {}
    for p in a.valuation.positions:
        h = a.histories.get(p.ticker)
        if h is None or p.market_value_base is None or len(h.bars) < 2:
            continue
        c = h.bars["close"]
        r = float(c.iloc[-1] / c.iloc[-2] - 1)
        mv = float(p.market_value_base)
        day[p.ticker] = (mv - mv / (1 + r), r)
    return day


def portfolio_lines(a: Assessment) -> list[str]:
    v = a.valuation
    base = a.base_currency
    if v.invested_value_base is None:
        return ["Portfolio: value unavailable (missing prices)"]
    day = day_moves(a)
    total = float(v.total_value_base or v.invested_value_base)
    lines = []
    if day:
        pnl = sum(x for x, _ in day.values())
        pct = pnl / (total - pnl) if total - pnl else 0.0
        lines.append(f"Portfolio {total:,.0f} {base}, today {pnl:+,.0f} {base} ({pct:+.1%})")
    else:
        lines.append(f"Portfolio {total:,.0f} {base}, today's move n/a")
    if v.unrealised_pnl_base is not None:
        cost = float(v.invested_value_base) - float(v.unrealised_pnl_base)
        if cost:
            lines[0] += f"; vs cost {float(v.unrealised_pnl_base):+,.0f} ({float(v.unrealised_pnl_base) / cost:+.1%})"
    if len(day) >= 2:
        ranked = sorted(day.items(), key=lambda kv: kv[1][1])
        worst, best = ranked[0], ranked[-1]
        lines.append(f"Movers: {best[0]} {best[1][1]:+.1%}, {worst[0]} {worst[1][1]:+.1%}"
                     " (price move; ETFs included)")
    dates = [p.price_as_of for p in v.positions if p.price_as_of]
    if dates and max(dates).date() < datetime.now(UTC).date() - timedelta(days=3):
        lines.append(f"Prices are from {max(dates):%Y-%m-%d} (market closed or data stale)")
    return lines


def material_items(bundle: NewsBundle) -> list[NewsItem]:
    return [i for i in bundle.items if _MATERIAL.search(i.headline) and not _FILLER.search(i.headline.strip())]


def news_lines(news: dict[str, tuple[NewsBundle, TickerNewsSummary | None]]) -> list[NewsLine]:
    out: list[NewsLine] = []
    for t, (bundle, summary) in news.items():
        if summary is not None and summary.points:
            if summary.sentiment == "insufficient_data":
                continue
            p = summary.points[0]
            cited = next((i for i in summary.items if i.id in p.cites), None)
            ref = f"{cited.source}, {cited.published_at:%d %b}" if cited else ""
            out.append(NewsLine(t, p.text, ref, True))
        elif summary is None:
            items = material_items(bundle)
            if items:
                i = items[0]
                out.append(NewsLine(t, i.headline, f"{i.source}, {i.published_at:%d %b}", False))
    return out[:MAX_NEWS_LINES]


def catalyst_lines(a: Assessment, today: date, within_days: int = 7) -> list[str]:
    out = []
    for t, p in a.profiles.items():
        d = p.fundamentals.get("next_earnings")
        if not d or p.quote_type == "ETF":
            continue
        try:
            when = date.fromisoformat(str(d))
        except ValueError:
            continue
        if 0 <= (when - today).days <= within_days:
            out.append(f"{t} reports earnings on {when:%d %b}")
    return out


def review_lines(recs: list[Recommendation]) -> list[str]:
    """One line per holding the thesis engine wants looked at: a validated call, or a review flag."""
    out = []
    for r in recs:
        if r.action and r.action != "Hold":
            out.append(f"{r.ticker}: thesis review suggests {r.action} ({r.confidence} confidence). "
                       "`agent recommend` has the reasoning")
        elif r.needs_review and not r.action:
            out.append(f"{r.ticker}: {r.summary}")
    return out


def build_briefing(a: Assessment, news: dict[str, tuple[NewsBundle, TickerNewsSummary | None]],
                   alerts: list[DropAlert], now: datetime | None = None,
                   still_open: list[str] | None = None, recs: list[Recommendation] | None = None) -> Briefing:
    now = now or datetime.now(UTC)
    notes = []
    stale = [i for i in a.issues if "stale" in i.lower() or "unavailable" in i.lower() or "no price" in i.lower()]
    if stale:
        notes.append(f"{len(stale)} data issue(s), e.g. {stale[0]}")
    return Briefing(generated_at=now, market=market_line(a), portfolio=portfolio_lines(a), news=news_lines(news),
                    catalysts=catalyst_lines(a, now.date()), alerts=alerts, notes=notes,
                    still_open=still_open or [], reviews=review_lines(recs or []))


def render_briefing(b: Briefing) -> str:
    lines = [f"Daily briefing, {b.generated_at:%a %d %b %Y}", "", f"• {b.market}"]
    lines += [f"• {x}" for x in b.portfolio]
    if b.news:
        lines.append("• News that touches a holding:")
        for n in b.news:
            tag = "" if n.from_model else " [headline match]"
            lines.append(f"   - {n.ticker}: {n.text}" + (f" ({n.ref})" if n.ref else "") + tag)
    if b.catalysts:
        lines += [f"• Coming up: {c}" for c in b.catalysts]
    if b.reviews:
        lines.append("• Thesis review:")
        lines += [f"   - {r}" for r in b.reviews]
    for al in b.alerts:
        lines += ["", render_alert_text(al) if al.assessment else render_alert_compact(al)]
    if b.still_open:
        lines += ["", "• Still below the level already reported: " + ", ".join(b.still_open)
                  + " (not repeated; `agent alerts` shows all)"]
    lines.append("")
    if b.alerts:
        lines.append("• Alert above: nothing is automatic, you decide.")
    elif b.reviews:
        lines.append("• A review flag asks you to re-check the thesis, it is not a trade. You decide.")
    else:
        lines.append("• No action needed.")
    lines += [f"• Note: {n}" for n in b.notes]
    return "\n".join(lines)
