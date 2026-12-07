"""Streamlit front end. Talks to the FastAPI layer over HTTP only, so it can be replaced by another UI.

Run with `agent serve`. Settings: AGENT_API_URL (default http://127.0.0.1:8765).
"""

from __future__ import annotations

import os
from datetime import datetime

import altair as alt
import httpx
import pandas as pd
import streamlit as st

API = os.environ.get("AGENT_API_URL", "http://127.0.0.1:8765")
DISCLAIMER = "Informational only, not financial, investment or tax advice. This app never trades."

st.set_page_config(page_title="Portfolio", page_icon="📈", layout="centered", initial_sidebar_state="collapsed")
st.markdown("""
<style>
  .block-container {padding-top: 2.2rem; padding-bottom: 3rem; max-width: 860px;}
  [data-testid="stMetricValue"] {font-size: 1.45rem;}
  .small {font-size: 0.85rem; opacity: 0.75;}
  .pill {display:inline-block; padding: 0.05rem 0.55rem; border-radius: 999px; font-size: 0.8rem;
         border: 1px solid rgba(128,128,128,.35); margin-right: .3rem;}
</style>""", unsafe_allow_html=True)


# --- API client ----------------------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def api(method: str, path: str, **kw):
    headers = {"Authorization": f"Bearer {st.session_state['token']}"} if st.session_state.get("token") else {}
    try:
        r = httpx.request(method, API + path, headers=headers, timeout=300, **kw)
    except httpx.HTTPError as exc:
        raise ApiError(0, f"The API is not reachable at {API} ({type(exc).__name__}).") from None
    if r.status_code == 401 and path != "/api/login":
        st.session_state.pop("token", None)
        st.rerun()
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        raise ApiError(r.status_code, str(detail))
    return r.json()


def load(path: str, spinner: str):
    refresh = st.session_state.pop(f"refresh:{path}", False)
    with st.spinner(spinner):
        try:
            return api("GET", path, params={"refresh": refresh})
        except ApiError as e:
            st.error(e.detail)
            if e.status == 409:
                st.page_link(PAGES["settings"], label="Go to Settings to upload a statement", icon="⚙️")
            st.stop()


def refresh_button(path: str, key: str) -> None:
    if st.button("Refresh data", key=key, icon="🔄", help="Fetch fresh prices and news"):
        st.session_state[f"refresh:{path}"] = True
        st.rerun()


# --- Formatting ----------------------------------------------------------------------------------------

def eur(x: float | None, signed: bool = False, places: int = 0) -> str:
    if x is None:
        return "n/a"
    s = f"{x:+,.{places}f}" if signed else f"{x:,.{places}f}"
    return f"€{s}" if not signed else s.replace("+", "+€").replace("-", "−€")


def pct(x: float | None, signed: bool = True, places: int = 1) -> str:
    if x is None:
        return "n/a"
    return (f"{x * 100:+.{places}f}%" if signed else f"{x * 100:.{places}f}%").replace("-", "−")


def delta(x: float | None) -> str | None:
    """st.metric only colours a delta red when it starts with an ASCII minus."""
    return None if x is None else f"{x * 100:+.1f}%"


def when(ts: str | None) -> str:
    if not ts:
        return "n/a"
    return datetime.fromisoformat(ts).strftime("%d %b %Y, %H:%M UTC")


def esc(text: str) -> str:
    for ch in "\\`*_[]<>#|$~":
        text = text.replace(ch, "\\" + ch)
    return text


LEVEL_ICON = {"warning": "🔴", "review": "🟠", "ok": "🟢", "info": "▫️"}


def findings(items: list[dict]) -> None:
    for f in items:
        st.markdown(f"{LEVEL_ICON.get(f['level'], '▫️')} {esc(f['text'])}")


def footer() -> None:
    st.divider()
    st.caption(DISCLAIMER)


def hbar(rows: list[dict], label: str = "label", value: str = "weight", fmt: str = ".0%",
         height_per_row: int = 26) -> alt.Chart:
    df = pd.DataFrame(rows)
    return (alt.Chart(df).mark_bar(cornerRadiusEnd=3).encode(
        x=alt.X(f"{value}:Q", axis=alt.Axis(format=fmt, title=None, grid=False)),
        y=alt.Y(f"{label}:N", sort="-x", title=None, axis=alt.Axis(labelLimit=180)),
        tooltip=[alt.Tooltip(f"{label}:N"), alt.Tooltip(f"{value}:Q", format=".1%")],
    ).properties(height=max(len(df) * height_per_row, 60)))


# --- Login ---------------------------------------------------------------------------------------------

def login() -> None:
    st.title("Portfolio")
    st.caption("Private. Sign in to continue.")
    try:
        h = api("GET", "/api/health")
    except ApiError as e:
        st.error(e.detail)
        st.stop()
    if not h.get("auth_configured"):
        st.error("APP_PASSWORD is not set on the server, so nobody can sign in. Set it and restart.")
        st.stop()
    with st.form("login"):
        pw = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in", type="primary", use_container_width=True):
            try:
                st.session_state["token"] = api("POST", "/api/login", json={"password": pw})["token"]
                st.rerun()
            except ApiError as e:
                st.error(e.detail)
    footer()


# --- Pages ---------------------------------------------------------------------------------------------

def page_today() -> None:
    d = load("/api/today", "Fetching prices and news…")
    p = d["portfolio"]
    st.title("Today")
    st.caption(f"Updated {when(d['generated_at'])}")

    if d["action_needed"]:
        st.warning(f"{d['alert_count']} alert(s) need a look. You decide; nothing is automatic.", icon="⚠️")
        st.page_link(PAGES["alerts"], label="Open alerts", icon="🔔")
    else:
        st.success("No action needed.", icon="✅")

    c1, c2, c3 = st.columns(3)
    c1.metric("Portfolio", eur(p["total"]))
    c2.metric("Today", eur(p["day_change"], signed=True), delta(p["day_change_pct"]))
    c3.metric("Vs cost", eur(p["unrealised"], signed=True), delta(p["unrealised_pct"]))
    if p["total"] is not None and p["capital_planned"]:
        share = min(p["total"] / p["capital_planned"], 1.0)
        st.progress(share, text=f"Invested {eur(p['total'])} of {eur(p['capital_planned'])} planned "
                                f"({eur(p['still_to_add'])} still to add)")

    st.subheader("Return target")
    st.markdown(f"Target **{pct(d['target_low'], False, 0)}–{pct(d['target_high'], False, 0)} a year**: "
                "a benchmark to watch, not a reason to take more risk.")
    if d["target_findings"]:
        findings(d["target_findings"])
    else:
        st.caption("Not enough shared price history yet for a 12-month or year-to-date figure "
                   "(your newest holdings are only a few months old).")

    st.subheader("Market")
    rows = [{"Index": m["label"], "Last": m["value"], "1 day": m["change_1d"]} for m in d["market"]]
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True, column_config={
        "Last": st.column_config.NumberColumn(format="%.2f"),
        "1 day": st.column_config.NumberColumn(format="percent")})

    st.subheader("Briefing")
    with st.container(border=True):
        for line in d["briefing"].splitlines():
            if not line.strip():
                continue
            if line.startswith("Daily briefing"):
                st.markdown(f"**{esc(line)}**")
            elif line.startswith("ALERT"):
                st.markdown(f"🔔 **{esc(line)}**")
            else:
                st.markdown(esc(line))
    if d["notes"]:
        with st.expander("Data notes"):
            for n in d["notes"]:
                st.markdown(f"- {esc(n)}")
    refresh_button("/api/today", "r_today")
    footer()


def page_portfolio() -> None:
    d = load("/api/portfolio", "Valuing holdings and replaying past sell-offs…")
    s = d["summary"]
    st.title("Portfolio")
    st.caption(f"Updated {when(d['generated_at'])}")
    c1, c2, c3 = st.columns(3)
    c1.metric("Value", eur(s["total"]))
    c2.metric("Unrealised", eur(s["unrealised"], signed=True), delta(s["unrealised_pct"]))
    c3.metric("Realised (all time)", eur(s["realised"], signed=True))

    st.subheader("Holdings")
    df = pd.DataFrame(d["holdings"])
    show = df[["ticker", "kind", "weight", "cost_eur", "value_eur", "pnl_eur", "pnl_pct", "thesis_status"]]
    st.dataframe(show, hide_index=True, use_container_width=True, column_config={
        "ticker": st.column_config.TextColumn("Ticker", pinned=True),
        "kind": "Type",
        "weight": st.column_config.ProgressColumn("Weight", format="percent", min_value=0, max_value=1),
        "cost_eur": st.column_config.NumberColumn("Cost €", format="%.0f"),
        "value_eur": st.column_config.NumberColumn("Value €", format="%.0f"),
        "pnl_eur": st.column_config.NumberColumn("P&L €", format="%+.0f"),
        "pnl_pct": st.column_config.NumberColumn("P&L %", format="percent"),
        "thesis_status": "Thesis",
    })
    st.caption("Theses arrive in phase 2; until then every holding shows “No thesis yet”.")

    st.subheader("Allocation")
    tabs = st.tabs(list(d["allocation"]))
    for tab, (name, rows) in zip(tabs, d["allocation"].items(), strict=True):
        with tab:
            st.altair_chart(hbar(rows), use_container_width=True)
    c = d["concentration"]
    st.caption(f"Largest {pct(c['top1'], False)}, top 3 {pct(c['top3'], False)}, "
               f"effective number of holdings {c['effective_n']:.1f}. ETFs are shown as one line (no look-through).")

    r = d["risk"]
    st.subheader("Risk: plausible downside vs your limit")
    if r and r["worst_loss"] is not None:
        limit, worst = r["limit"], r["worst_loss"]
        status = "above" if worst > limit else "close to" if worst >= 0.85 * limit else "inside"
        colour = {"above": "#d64545", "close to": "#e0952f", "inside": "#3f9d5a"}[status]
        bars = pd.DataFrame([{"what": "Estimated downside", "loss": worst}])
        chart = alt.Chart(bars).mark_bar(color=colour, cornerRadiusEnd=3, size=24).encode(
            x=alt.X("loss:Q", scale=alt.Scale(domain=[0, max(limit * 1.5, worst * 1.1)]),
                    axis=alt.Axis(format=".0%", title=None)),
            y=alt.Y("what:N", title=None, axis=None)).properties(height=50)
        lim = pd.DataFrame([{"what": "Estimated downside", "limit": limit, "label": f"limit {limit:.0%}"}])
        rule = alt.Chart(lim).mark_tick(color="#222", thickness=3, size=40).encode(x="limit:Q", y=alt.Y("what:N", axis=None))
        label = alt.Chart(lim).mark_text(align="left", dx=6, dy=-16, fontSize=12, color="#222").encode(
            x="limit:Q", y=alt.Y("what:N", axis=None), text="label:N")
        st.altair_chart(chart + rule + label, use_container_width=True)
        st.markdown(f"Worst estimate **{pct(worst, False, 0)}** ({esc(r['worst_label'] or '')}), "
                    f"**{status}** your {pct(limit, False, 0)} limit (black marker).")
        sc = pd.DataFrame([{"Scenario": x["name"], "Portfolio": x["portfolio_return"],
                            "Proxied by index": ", ".join(x["proxied"]) or "none"} for x in r["scenarios"]])
        if not sc.empty:
            st.dataframe(sc, hide_index=True, use_container_width=True,
                         column_config={"Portfolio": st.column_config.NumberColumn(format="percent")})
        st.caption("Today's weights replayed through past sell-offs. Holdings without that history are proxied by "
                   "the index times their own beta. An estimate, not a forecast.")
    else:
        st.info("Not enough price history to estimate the downside yet.")
    if r:
        m1, m2, m3 = st.columns(3)
        m1.metric("Volatility (1y)", pct(r["volatility"], False, 0))
        m2.metric("Beta", f"{r['beta']:.2f}" if r["beta"] is not None else "n/a")
        m3.metric("Worst fall (1y)", pct(r["max_drawdown_1y"], True, 0))
        with st.expander("Risk vs target, and review flags", expanded=True):
            findings(r["fit"] + r["flags"])
            st.caption("Flags start a review. They are never trades.")
        if r["consistency"]:
            with st.expander("Does your profile agree with itself?"):
                findings(r["consistency"])
    if d["issues"]:
        with st.expander(f"Data issues ({len(d['issues'])})"):
            for i in d["issues"]:
                st.markdown(f"- {esc(i)}")
    refresh_button("/api/portfolio", "r_pf")
    footer()


def page_alerts() -> None:
    d = load("/api/alerts", "Checking for sharp drops…")
    st.title("Alerts")
    if not d["model_available"]:
        st.caption("No Claude key on the server: causes are not assessed yet, so every leaning is hold.")
    if not d["alerts"]:
        st.success("No sharp drops in your holdings. No action needed.", icon="✅")
    for a in d["alerts"]:
        with st.container(border=True):
            st.markdown(f"### {esc(a['company'] or a['ticker'])} ({esc(a['ticker'])})")
            st.markdown(" ".join(f"<span class='pill'>{t}</span>" for t in a["triggers"]), unsafe_allow_html=True)
            st.markdown("**1 · What happened**")
            if a["what_happened"]:
                for e in a["what_happened"]:
                    st.markdown(f"- {esc(e['text'])}")
                    for src in e["sources"]:
                        st.caption(src)
            else:
                st.markdown("No explanation found in the news I could check.")
            st.markdown("**2 · Business or sentiment?**")
            cause = {"thesis_or_business_change": "Business / thesis change",
                     "market_or_sentiment": "Market or sentiment; business unchanged on the evidence",
                     "unclear": "Unclear from the news"}.get(a["cause"], "Not assessed")
            st.markdown(f"{cause}." + (f" {esc(a['cause_reasoning'])}" if a["cause_reasoning"] else ""))
            st.markdown("**3 · Valuation now**")
            st.markdown(esc(", ".join(a["valuation"])) if a["valuation"] else "Valuation data unavailable.")
            st.markdown("**4 · Options (you decide)**")
            st.markdown(f"Leaning **{a['leaning'].upper()}**, confidence **{a['confidence']}**."
                        + (f" {esc(a['reasoning'])}" if a["reasoning"] else ""))
            for n in a["notes"]:
                st.caption(n)
            if a["last_decision"]:
                ld = a["last_decision"]
                st.info(f"You chose **{ld['choice'].upper()}** on {when(ld['decided_at'])}."
                        + (f" Note: {esc(ld['note'])}" if ld["note"] else ""))
            with st.form(f"decide_{a['ticker']}"):
                choice = st.radio("Your decision", ["hold", "add", "trim"], horizontal=True,
                                  format_func=str.capitalize, index=["hold", "add", "trim"].index(a["leaning"]))
                note = st.text_input("Why (optional)", placeholder="e.g. thesis intact, waiting for earnings")
                if st.form_submit_button("Record decision"):
                    try:
                        api("POST", "/api/alerts/decision", json={"ticker": a["ticker"], "choice": choice, "note": note})
                        st.toast("Decision recorded")
                        st.rerun()
                    except ApiError as e:
                        st.error(e.detail)
            st.caption("A fall alone is not a reason to sell. Recording a decision does not place a trade.")
    st.subheader("Your decisions")
    if d["history"]:
        h = pd.DataFrame(d["history"])[["decided_at", "ticker", "choice", "leaning", "confidence", "note"]]
        h["decided_at"] = pd.to_datetime(h["decided_at"]).dt.strftime("%Y-%m-%d")
        st.dataframe(h, hide_index=True, use_container_width=True, column_config={
            "decided_at": "Date", "ticker": "Ticker", "choice": "You chose", "leaning": "Alert leaned",
            "confidence": "Confidence", "note": "Note"})
    else:
        st.caption("No decisions recorded yet.")
    refresh_button("/api/alerts", "r_alerts")
    footer()


def page_settings() -> None:
    st.title("Settings")
    try:
        form = api("GET", "/api/settings/profile")
        themes = api("GET", "/api/settings/themes")
        status = api("GET", "/api/settings/status")
    except ApiError as e:
        st.error(e.detail)
        st.stop()

    st.subheader("Investor profile")
    st.caption("Saved to investor_profile.yaml, the single source of truth for every screen and report.")
    with st.form("profile"):
        cap = st.number_input("Planned capital (EUR)", min_value=100.0, value=float(form["capital_eur"]), step=500.0)
        c1, c2 = st.columns(2)
        t_lo = c1.number_input("Target return, low (% a year)", 0.0, 100.0, float(form["target_low_pct"]), 1.0)
        t_hi = c2.number_input("Target return, high (% a year)", 0.0, 100.0, float(form["target_high_pct"]), 1.0)
        h_lo = c1.number_input("Horizon, from (years)", 0.5, 30.0, float(form["horizon_low_years"]), 0.5)
        h_hi = c2.number_input("Horizon, to (years)", 0.5, 30.0, float(form["horizon_high_years"]), 0.5)
        dd = st.slider("Largest fall you can tolerate (%)", 5, 60, int(form["max_drawdown_pct"]))
        warn = st.checkbox("Warn me when the estimated downside exceeds this", value=form["alert_on_downside"])
        th = st.multiselect("Preferred themes", options=sorted(set(themes) | set(form["preferred_themes"])),
                            default=form["preferred_themes"])
        ex = st.text_input("Exclusions (tickers or sectors, comma separated)", ", ".join(form["exclusions"]))
        if st.form_submit_button("Save profile", type="primary"):
            body = {"capital_eur": cap, "target_low_pct": t_lo, "target_high_pct": t_hi, "horizon_low_years": h_lo,
                    "horizon_high_years": h_hi, "max_drawdown_pct": dd, "alert_on_downside": warn,
                    "preferred_themes": th, "exclusions": [x for x in ex.split(",") if x.strip()]}
            try:
                api("PUT", "/api/settings/profile", json=body)
                st.success("Profile saved. Screens use it from the next refresh.")
            except ApiError as e:
                st.error(e.detail)

    st.subheader("Revolut statement")
    st.caption("Invest → Stocks → ⋯ → Documents → Account statement, full history, as CSV. "
               "It is checked before it replaces the current file, and the old one is kept as a backup.")
    up = st.file_uploader("Upload CSV", type=["csv"])
    if up is not None and st.button("Replace statement", type="primary"):
        try:
            res = api("POST", "/api/settings/statement", files={"file": (up.name, up.getvalue(), "text/csv")})
            st.success(f"Saved: {res['transactions']} transactions, {res['open_positions']} open positions.")
            for w in res["warnings"]:
                st.warning(w)
        except ApiError as e:
            st.error(e.detail)

    st.subheader("Telegram and keys")
    k = status["keys"]

    def yes(b: bool) -> str:
        return "✅ set" if b else "— not set"

    st.markdown(f"- Telegram bot token and chat id: {yes(k['telegram'])}\n"
                f"- Claude (ANTHROPIC_API_KEY): {yes(k['anthropic'])}\n"
                f"- Finnhub news (FINNHUB_API_KEY): {yes(k['finnhub'])}\n"
                f"- Stable sign-in secret (APP_SECRET): {yes(k['app_secret'])}")
    st.caption("Keys are read from environment variables or .env on the server. They are never shown or stored here.")
    if st.button("Send a test message to Telegram", disabled=not k["telegram"]):
        try:
            api("POST", "/api/settings/telegram/test")
            st.success("Sent. Check Telegram.")
        except ApiError as e:
            st.error(e.detail)
    st.divider()
    if st.button("Sign out"):
        st.session_state.pop("token", None)
        st.rerun()
    footer()


def coming(title: str, phase: int, what: str, needs: str) -> None:
    st.title(title)
    st.info(f"Arrives in phase {phase}. {what}", icon="🛠️")
    st.caption(f"Needs: {needs}. Nothing here is shown until it is real data.")
    footer()


def page_holding() -> None:
    coming("Holding detail", 2, "Thesis, evidence with sources and dates, valuation context, bear case, news that "
           "matters, past recommendations and the current view with confidence, plus “Run analysis now”.",
           "theses per holding and a Claude key")


def page_discovery() -> None:
    st.title("Discovery")
    st.caption("New ideas that fit your investor profile. Advisory only: nothing is bought for you.")
    try:
        run = api("GET", "/api/discovery")["run"]
    except ApiError as exc:
        st.error(exc.detail)
        footer()
        return
    if not run:
        st.info("No discovery run yet. Run `agent discover` on the server (or wait for the weekly timer).")
        footer()
        return
    st.caption(f"Run {run['generated_at'][:16].replace('T', ' ')} UTC · {run['considered']} names from the "
               f"{run['universe_source']}")
    for n in run["notes"]:
        st.warning(n)
    if not run["ideas"]:
        st.info("Nothing fits your profile well enough this time. Holding what you have is fine.")
    for i in run["ideas"]:
        call = f"{i['verdict']} · {i['conviction']} conviction" if i.get("verdict") else "screen only, not reviewed"
        with st.expander(f"{i['rank']}. {i['name'] or i['symbol']} ({i['symbol']}) · {i['lane']} · {call} · "
                         f"about {i['sizing']['eur']:,.0f} EUR", expanded=i["rank"] == 1):
            st.caption(f"{i.get('sector') or ''} · {i.get('country') or ''} · theme {i.get('theme') or 'none'} · "
                       f"evidence: {i.get('evidence_depth') or ''} · score {i['score']:.2f}")
            st.dataframe(pd.DataFrame([i["factors"]]), hide_index=True, width="stretch")
            if i["sizing"].get("note"):
                st.warning("Size: " + i["sizing"]["note"])
            c = i.get("case")
            if not c:
                st.info("No buy case: ranked by the screen only.")
                continue

            def cl(x: dict) -> str:
                return f"{x['text']} [{', '.join(x['cites'])}]"

            st.markdown(f"**Buy case.** {cl(c['buy_case'])}")
            st.markdown(f"**What must happen** (for your target range; not a forecast). {cl(c['what_must_happen'])}")
            st.markdown(f"**Valuation: {c['valuation_view']}**\n" + "\n".join(f"- {cl(v)}" for v in c["valuation"]))
            st.markdown("**Risks**\n" + "\n".join(f"- {cl(v)}" for v in c["risks"]))
            st.markdown(f"**Case against.** {cl(c['counter_argument'])}")
            st.markdown(f"**Portfolio fit.** {c['portfolio_fit']}")
            if c.get("replaces"):
                st.markdown(f"**Would replace.** {c['replaces']}")
            t = c["thesis"]
            st.markdown(f"**Draft thesis** ({t['horizon']}). {t['why_own']}\n\n"
                        + "\n".join(f"- must remain true: {x}" for x in t["must_remain_true"]) + "\n"
                        + "\n".join(f"- would prove wrong: {x}" for x in t["would_prove_wrong"]))
            if i.get("panel"):
                st.markdown("**Analyst panel:** " + "; ".join(
                    f"{v['title']} {v['leaning'] or 'no view'} ({v['confidence'] or '-'})" for v in i["panel"]["views"]))
            gaps = c.get("data_limitations", []) + i.get("data_gaps", [])
            if gaps:
                st.caption("Data limitations: " + "; ".join(gaps))
            st.caption(f"Keep it: `agent discover --adopt {i['symbol']}` saves the draft thesis for review.")
    st.subheader(f"Considered and rejected ({len(run['rejected'])})")
    if run["rejected"]:
        st.dataframe(pd.DataFrame(run["rejected"])[["symbol", "name", "stage", "reason"]], hide_index=True,
                     width="stretch")
    footer()


def page_track() -> None:
    st.title("Track record")
    st.caption("What the agent recommended, and how those calls did afterwards. Read-only.")
    try:
        t = api("GET", "/api/track")
    except ApiError as exc:
        st.error(exc.detail)
        footer()
        return
    st.subheader("Latest per holding")
    if t["latest"]:
        st.dataframe(pd.DataFrame(t["latest"]), hide_index=True, width="stretch")
        tickers = sorted({r["ticker"] for r in t["history"]})
        pick = st.selectbox("History for", tickers)
        st.dataframe(pd.DataFrame([r for r in t["history"] if r["ticker"] == pick]), hide_index=True, width="stretch")
    else:
        st.info("Nothing logged yet. `agent briefing` and `agent recommend` log every run.")
    st.subheader(f"Outcomes (vs {t['benchmark']})")
    if t["outcomes"]:
        df = pd.DataFrame(t["outcomes"])
        st.dataframe(df, hide_index=True, width="stretch")
        st.caption("Hit = Buy more then price rose, or Trim/Sell then price fell. Local-currency prices, no FX. "
                   "Small samples are anecdotes, not evidence.")
    else:
        st.info("Nothing to evaluate yet: 5, 20 and 60 trading days must pass after a logged recommendation.")
    if t["skipped"]:
        st.caption("Skipped: " + ", ".join(f"{k} ({v})" for k, v in t["skipped"].items()))
    st.subheader("Full reports")
    if t["reports"]:
        name = st.selectbox("Report", t["reports"])
        st.markdown(api("GET", f"/api/reports/{name}")["markdown"])
    else:
        st.info("No reports yet. `agent briefing` saves one each run.")
    footer()


PAGES = {
    "today": st.Page(page_today, title="Today", icon="☀️", default=True, url_path="today"),
    "portfolio": st.Page(page_portfolio, title="Portfolio", icon="📊", url_path="portfolio"),
    "holding": st.Page(page_holding, title="Holding detail", icon="🔍", url_path="holding"),
    "discovery": st.Page(page_discovery, title="Discovery", icon="🧭", url_path="discovery"),
    "alerts": st.Page(page_alerts, title="Alerts", icon="🔔", url_path="alerts"),
    "track": st.Page(page_track, title="Track record", icon="📈", url_path="track-record"),
    "settings": st.Page(page_settings, title="Settings", icon="⚙️", url_path="settings"),
}

if not st.session_state.get("token"):
    login()
else:
    nav = st.navigation(list(PAGES.values()), position="top")
    nav.run()
