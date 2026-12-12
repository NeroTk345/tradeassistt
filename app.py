"""TradeAssist Streamlit dashboard (paper trading only).

Run:  streamlit run app.py
"""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from core import risk
from core.broker import BrokerError, RiskRejected
from core.services import Services

SERIES_1, SERIES_2, NEUTRAL = "#257de0", "#f47230", "#8c8c8c"  # categorical slots 1-2 + recessive gray

st.set_page_config(page_title="TradeAssist (Paper)", layout="wide")


@st.cache_resource
def get_services() -> Services:
    return Services()


svc = get_services()
cfg = svc.settings
ss = st.session_state
ss.setdefault("setups", None)
ss.setdefault("backtest", None)
ss.setdefault("notes", {})

if not cfg.paper_trading:
    st.error("PAPER_TRADING=false is not supported. Set PAPER_TRADING=true in .env and restart.")
    st.stop()

# ---------------------------------------------------------------- sidebar
with st.sidebar:
    st.markdown("### TradeAssist")
    st.success("PAPER TRADING MODE")
    st.caption(f"Data source: **{cfg.data_source}**")
    st.caption(f"AI analyst: **{'Claude (' + cfg.anthropic_model + ')' if cfg.ai_enabled else 'mock (no API key)'}**")
    universe_text = st.text_area("Universe (comma separated)", ", ".join(cfg.universe), height=120)
    universe = [t.strip().upper() for t in universe_text.replace("\n", ",").split(",") if t.strip()]
    years = st.slider("Backtest history (years)", 2, 15, 6)
    if st.button("Refresh price data"):
        svc._frames.clear()
        ss.setups = ss.backtest = None
        st.rerun()
    st.divider()
    st.caption(
        f"Hard limits: {risk.MAX_RISK_PER_TRADE:.0%} risk/trade, {risk.MAX_OPEN_POSITIONS} positions max, "
        f"{risk.DAILY_LOSS_LIMIT:.0%} daily loss kill-switch."
    )

if cfg.data_source != "yfinance":
    st.warning(f"DATA_SOURCE={cfg.data_source}: results may use SYNTHETIC prices. Check the data_source column.")

# ---------------------------------------------------------------- KPIs
pf = svc.portfolio()
acct = pf["account"]
k1, k2, k3, k4, k5 = st.columns(5)
k1.metric("Equity", f"${acct['equity']:,.0f}", f"{acct['equity'] / acct['initial_equity'] - 1:+.2%} total")
k2.metric("Cash", f"${acct['cash']:,.0f}")
k3.metric(f"Daily drawdown (limit {risk.DAILY_LOSS_LIMIT:.0%})", f"{acct['daily_drawdown']:.2%}")
k4.metric("Positions (+pending)", f"{acct['open_positions']} (+{acct['pending_tickets']}) / {risk.MAX_OPEN_POSITIONS}")
k5.metric("New tickets", "HALTED" if acct["kill_switch"] else ("allowed" if pf["new_tickets_allowed"] else "blocked"))
if acct["kill_switch"]:
    st.error("Daily loss kill-switch is active. No new trade tickets or approvals until tomorrow.")
if pf["stops_triggered"]:
    st.error(f"Stop price breached at last close: {', '.join(pf['stops_triggered'])}. Review in Portfolio.")

tab_scr, tab_bt, tab_ai, tab_tix, tab_pf = st.tabs(
    ["Screener", "Backtest", "AI Research", "Pending Trade Tickets", "Portfolio"])


def fmt_pct(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    out = df.copy()
    for c in cols:
        if c in out:
            out[c] = out[c].map(lambda v: f"{v:.2%}" if isinstance(v, (int, float)) else v)
    return out


# ---------------------------------------------------------------- screener
with tab_scr:
    c1, c2 = st.columns([1, 4])
    if c1.button("Run screener", type="primary"):
        with st.spinner("Screening..."):
            ss.setups = svc.screener(universe)
    if ss.setups is None:
        st.info("Run the screener to find pullback setups (close > SMA200, RSI(2) < 10).")
    else:
        df = pd.DataFrame(ss.setups)
        n_sig = int(df["signal"].sum())
        c2.markdown(f"**{n_sig}** active signal(s) of {len(df)} tickers. Entries assume the next open.")
        cols = ["ticker", "signal", "as_of", "close", "rsi", "sma_trend", "trend_ok", "stop_price",
                "stop_distance_pct", "preview_qty", "preview_risk", "data_source", "error"]
        st.dataframe(fmt_pct(df[cols], ["stop_distance_pct"]), hide_index=True, width="stretch")

        signals = [s for s in ss.setups if s["signal"]]
        for s in signals:
            with st.container(border=True):
                a, b, c, d = st.columns([2, 1, 1, 1])
                a.markdown(f"**{s['ticker']}**: close {s['close']}, RSI(2) {s['rsi']}, stop {s['stop_price']} "
                           f"({s['stop_distance_pct']:.1%}), preview {s['preview_qty']} sh")
                if b.button("AI research", key=f"res_{s['ticker']}"):
                    with st.spinner(f"Researching {s['ticker']}..."):
                        ss.notes[s["ticker"]] = svc.research(s["ticker"], s)
                note = ss.notes.get(s["ticker"])
                c.caption(f"AI: {note['recommendation']} / {note['risk_rating']} risk" if note else "AI: no note yet")
                if d.button("Create ticket", key=f"tix_{s['ticker']}"):
                    try:
                        t = svc.create_ticket_from_setup(s, note)
                        st.success(f"Ticket #{t.id}: BUY {t.qty} {t.ticker}, risk ${t.risk_amount:,.2f}. "
                                   "Approve it in Pending Trade Tickets.")
                    except (RiskRejected, ValueError) as exc:
                        st.error(f"Rejected by risk engine: {exc}")

# ---------------------------------------------------------------- backtest
with tab_bt:
    if st.button("Run backtest", type="primary"):
        with st.spinner("Backtesting..."):
            ss.backtest = svc.backtest(universe, years)
    bt = ss.backtest
    if bt is None:
        st.info("Signals lagged 1 bar, fills at next open, "
                f"{cfg.slippage_pct:.2%} slippage + {cfg.commission_pct:.2%} commission per side.")
    else:
        agg = bt["aggregate"]
        m = st.columns(5)
        m[0].metric("Avg CAGR", f"{agg.get('avg_cagr', 0):.2%}")
        m[1].metric("Avg Sharpe", f"{agg.get('avg_sharpe', 0):.2f}")
        m[2].metric("Worst max DD", f"{agg.get('worst_max_drawdown', 0):.2%}")
        m[3].metric("Pooled win rate", f"{agg.get('pooled_win_rate', 0):.1%}")
        m[4].metric("Total trades", agg.get("total_trades", 0))
        st.caption(f"Data: {', '.join(bt['data_sources'])}. {bt['assumptions']['note']}")
        per = pd.DataFrame(bt["per_ticker"])
        st.dataframe(fmt_pct(per, ["total_return", "cagr", "max_drawdown", "win_rate", "avg_trade_return",
                                   "exposure"]), hide_index=True, width="stretch")
        if bt["errors"]:
            st.warning(f"Failed: {bt['errors']}")

        results = getattr(svc, "_last_results", {})
        if results:
            pick = st.selectbox("Inspect ticker", sorted(results))
            r = results[pick]
            fig = go.Figure(go.Scatter(x=r.equity.index, y=r.equity, name="Equity",
                                       line=dict(color=SERIES_1, width=2)))
            fig.update_layout(title=f"{pick} equity curve", height=320, margin=dict(l=10, r=10, t=40, b=10),
                              hovermode="x unified", showlegend=False, yaxis_tickprefix="$")
            st.plotly_chart(fig, width="stretch")

            sig = r.signals.iloc[-504:]
            pfig = go.Figure()
            pfig.add_trace(go.Scatter(x=sig.index, y=sig["close"], name="Close", line=dict(color=SERIES_1, width=2)))
            pfig.add_trace(go.Scatter(x=sig.index, y=sig["sma_trend"], name="SMA200",
                                      line=dict(color=NEUTRAL, width=2, dash="dot")))
            if not r.trades.empty:
                tr = r.trades[r.trades["entry_date"] >= sig.index[0]]
                pfig.add_trace(go.Scatter(x=tr["entry_date"], y=tr["entry_price"], mode="markers", name="Entry",
                                          marker=dict(symbol="triangle-up", size=10, color=SERIES_1,
                                                      line=dict(color="white", width=2))))
                pfig.add_trace(go.Scatter(x=tr["exit_date"], y=tr["exit_price"], mode="markers", name="Exit",
                                          marker=dict(symbol="triangle-down", size=10, color=SERIES_2,
                                                      line=dict(color="white", width=2)),
                                          text=tr["exit_reason"], hovertemplate="%{x}<br>%{y:.2f} (%{text})"))
            pfig.update_layout(title=f"{pick}: last 2 years with trades", height=380,
                               margin=dict(l=10, r=10, t=40, b=10), hovermode="x unified",
                               legend=dict(orientation="h", y=1.02, x=1, xanchor="right", yanchor="bottom"))
            st.plotly_chart(pfig, width="stretch")
            with st.expander("Trade list"):
                st.dataframe(r.trades, hide_index=True, width="stretch")

# ---------------------------------------------------------------- AI research
with tab_ai:
    st.caption("Claude writes qualitative notes only. It never sees or sets position sizes and cannot place orders.")
    ticker = st.text_input("Ticker", value=(ss.setups[0]["ticker"] if ss.setups else "AAPL")).upper().strip()
    if st.button("Generate risk note", type="primary") and ticker:
        with st.spinner("Analyzing..."):
            setup = svc.analyze_ticker(ticker)["setup"]
            ss.notes[ticker] = svc.research(ticker, setup)
    note = ss.notes.get(ticker) or svc.store.latest(ticker)
    if note:
        mode = note.get("mode")
        (st.info if mode == "claude" else st.warning)(
            f"Mode: {mode}" + (f" ({note.get('mock_reason')})" if mode == "mock" else f" ({note.get('model')})"))
        a, b, c = st.columns(3)
        a.metric("Recommendation", note["recommendation"])
        b.metric("Risk rating", note["risk_rating"])
        c.metric("Confidence", note["confidence"])
        st.markdown(f"**Summary.** {note['setup_summary']}")
        cols = st.columns(2)
        for col, key, label in ((cols[0], "bull_case", "Bull case"), (cols[1], "bear_case", "Bear case"),
                                (cols[0], "key_risks", "Key risks"), (cols[1], "event_risk_flags", "Event flags")):
            col.markdown(f"**{label}**\n" + "\n".join(f"- {x}" for x in note[key]) if note[key] else f"**{label}**: none")
        if note.get("headlines_used"):
            with st.expander("Headlines used"):
                st.write(note["headlines_used"])

# ---------------------------------------------------------------- tickets
with tab_tix:
    pending = svc.broker.list_tickets("PENDING")
    if not pending:
        st.info("No pending tickets. Create one from an active signal in the Screener tab.")
    prices = svc.last_prices([t.ticker for t in pending])
    for t in pending:
        px = prices.get(t.ticker)
        with st.container(border=True):
            st.markdown(f"#### #{t.id} BUY {t.qty} {t.ticker}")
            a, b, c, d = st.columns(4)
            a.metric("Planned entry", f"{t.entry_price:.2f}")
            b.metric("Stop", f"{t.stop_price:.2f}")
            c.metric("Risk at stop", f"${t.risk_amount:,.2f}")
            d.metric("Fill price (last close)", f"{px:.2f}" if px else "n/a")
            st.caption(t.rationale or "")
            if t.ai_note:
                with st.expander(f"AI note: {t.ai_note['recommendation']} / {t.ai_note['risk_rating']} risk "
                                 f"({t.ai_note.get('mode')})"):
                    st.json(t.ai_note)
            x, y, _ = st.columns([1, 1, 3])
            if x.button("Approve Paper Trade", key=f"ap_{t.id}", type="primary", disabled=px is None):
                try:
                    f = svc.broker.approve_ticket(t.id, px, prices=svc._held_prices())
                    st.success(f"Filled BUY {f.qty} {f.ticker} @ {f.price:.2f} (commission {f.commission:.2f})")
                    st.rerun()
                except (RiskRejected, BrokerError) as exc:
                    st.error(f"Not filled: {exc}")
            if y.button("Reject", key=f"rj_{t.id}"):
                svc.broker.reject_ticket(t.id)
                st.rerun()
    history = [t.to_dict() for t in svc.broker.list_tickets() if t.status != "PENDING"]
    if history:
        with st.expander("Ticket history"):
            st.dataframe(pd.DataFrame(history).drop(columns=["ai_note"]), hide_index=True, width="stretch")

# ---------------------------------------------------------------- portfolio
with tab_pf:
    if pf["positions"]:
        pos = pd.DataFrame(pf["positions"])
        st.dataframe(pos, hide_index=True, width="stretch")
        for p in pf["positions"]:
            label = f"Close {p['ticker']} at last close ({p['last_price']:.2f})" if p["last_price"] else None
            if label and st.button(label, key=f"cl_{p['ticker']}"):
                f = svc.broker.close_position(p["ticker"], p["last_price"])
                st.success(f"Sold {f.qty} {f.ticker} @ {f.price:.2f}, realized P&L {f.realized_pnl:,.2f}")
                st.rerun()
    else:
        st.info("No open positions.")
    fills = svc.broker.list_fills()
    if fills:
        st.markdown("**Fills**")
        st.dataframe(pd.DataFrame([f.to_dict() for f in fills]), hide_index=True, width="stretch")
