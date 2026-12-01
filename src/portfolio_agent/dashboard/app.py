"""Read-only Streamlit dashboard over the local database and reports. Run: `agent dashboard`.

It never fetches market data or contacts any service; it shows what `agent recommend`, `briefing` and
`watch` have already stored.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pandas as pd
import streamlit as st

from portfolio_agent import DISCLAIMER
from portfolio_agent.cache import Store
from portfolio_agent.config import load_config
from portfolio_agent.reco.backtest import backtest

st.set_page_config(page_title="Portfolio Agent", layout="wide")
cfg = load_config("config.yaml")
st.title("Portfolio Agent")
st.caption(DISCLAIMER)

if not Path(cfg.market_data.db_path).exists():
    st.info("No data yet. Run `agent recommend` first.")
    st.stop()
store = Store(cfg.market_data.db_path)
conn: sqlite3.Connection = store.conn

tab_reco, tab_prices, tab_bt, tab_reports = st.tabs(["Recommendations", "Prices", "Backtest", "Reports"])

with tab_reco:
    try:
        rows = conn.execute("SELECT generated_at, ticker, action, confidence, price, payload "
                            "FROM recommendations_log ORDER BY id DESC LIMIT 500").fetchall()
    except sqlite3.OperationalError:
        rows = []
    if not rows:
        st.info("recommendations_log is empty. Run `agent recommend`.")
    else:
        df = pd.DataFrame([{"when (UTC)": r[0][:16].replace("T", " "), "ticker": r[1], "action": r[2],
                            "confidence": r[3], "price": r[4],
                            "top reason": (json.loads(r[5]).get("reasons") or [""])[0]} for r in rows])
        latest = df.drop_duplicates("ticker")
        st.subheader("Latest per holding")
        st.dataframe(latest, hide_index=True, width="stretch")
        pick = st.selectbox("History for", sorted(df["ticker"].unique()))
        st.dataframe(df[df["ticker"] == pick], hide_index=True, width="stretch")

with tab_prices:
    syms = [r[0] for r in conn.execute("SELECT DISTINCT symbol FROM price_bars ORDER BY symbol")]
    if syms:
        sym = st.selectbox("Symbol", syms)
        px = pd.read_sql_query("SELECT date, close FROM price_bars WHERE symbol = ? ORDER BY date, fetched_at",
                               conn, params=(sym,), parse_dates=["date"]).drop_duplicates("date", keep="last")
        st.line_chart(px.set_index("date")["close"])
        st.caption("Adjusted daily closes from the local archive, in the listing's own currency.")
    else:
        st.info("No archived prices yet.")

with tab_bt:
    st.write("How logged recommendations did afterwards. Small samples are anecdotes, not evidence.")
    res = backtest(store, benchmark=cfg.benchmark)
    summ = res.summary()
    if summ:
        st.dataframe(pd.DataFrame(summ), hide_index=True, width="stretch")
    else:
        st.info("Nothing to evaluate yet: horizons (5, 20, 60 days) must elapse after a logged recommendation.")
    if res.skipped:
        st.caption("Skipped: " + ", ".join(f"{k} ({v})" for k, v in res.skipped.items()))

with tab_reports:
    files = sorted(Path(cfg.alerts.report_dir).glob("*.md"), reverse=True)
    if files:
        f = st.selectbox("Report", files, format_func=lambda p: p.name)
        st.markdown(f.read_text(encoding="utf-8"))
    else:
        st.info("No reports yet. Run `agent briefing`.")
