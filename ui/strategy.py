import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from ui.common import BLUE, GRAY, ORANGE, base_layout, get_services, kpis, pct, synthetic_warning, tone, universe

svc = get_services()
ss = st.session_state

st.title("Strategie-backtest")
st.caption(f"Pullback-strategie op historische data. Signalen worden een dag vertraagd (geen vooruitkijken), "
           f"instap op de volgende opening, {svc.settings.slippage_pct:.2%} slippage en "
           f"{svc.settings.commission_pct:.2%} commissie per transactie, maximaal 1% risico per trade.")
synthetic_warning(svc)

mine = [h.ticker for h in svc.my_holdings()]
c1, c2, c3 = st.columns([2, 1, 1])
choice = c1.radio("Aandelen", ["Standaardlijst", "Mijn aandelen", "Eigen lijst"], horizontal=True,
                  disabled=False)
years = c2.selectbox("Periode", [3, 6, 10, 15], index=1, format_func=lambda y: f"{y} jaar")
if choice == "Eigen lijst":
    raw = st.text_input("Tickers", "AAPL, MSFT, NVDA")
    tickers = [t.strip().upper() for t in raw.split(",") if t.strip()]
elif choice == "Mijn aandelen":
    tickers = mine
    if not mine:
        st.info("Je hebt nog geen aandelen ingevoerd onder Mijn portfolio.")
else:
    tickers = universe(svc)
c3.write("")
if c3.button("Start backtest", type="primary", icon=":material/play_arrow:", disabled=not tickers):
    with st.spinner(f"{len(tickers)} aandelen backtesten..."):
        ss.backtest = svc.backtest(tickers, years)
        ss.bt_results = dict(getattr(svc, "_last_results", {}))

bt = ss.get("backtest")
if not bt:
    st.stop()

agg = bt["aggregate"]
kpis([
    ("Gem. rendement per jaar", pct(agg.get("avg_cagr"), 2, sign=True), None, tone(agg.get("avg_cagr"))),
    ("Gem. Sharpe", f"{agg.get('avg_sharpe', 0):.2f}"),
    ("Slechtste daling", pct(agg.get("worst_max_drawdown"), 1), None, "bad"),
    ("Winstpercentage", pct(agg.get("pooled_win_rate"), 0), "van alle trades"),
    ("Trades", str(agg.get("total_trades", 0)), f"in {years} jaar"),
    ("Tijd belegd", pct(agg.get("avg_exposure"), 0), "rest staat in cash"),
])
st.caption(f"Data: {', '.join(bt['data_sources'])}. Elk aandeel is apart getest met zijn eigen startkapitaal; dit "
           "is geen simulatie van een portfolio met de limiet van 5 posities.")
if bt["errors"]:
    st.warning(f"Mislukt: {', '.join(bt['errors'])}")

per = pd.DataFrame(bt["per_ticker"])
st.dataframe(per.drop(columns=["data_source"]), hide_index=True, width="stretch", column_config={
    "ticker": "Ticker",
    **{c: st.column_config.NumberColumn(c, format="percent") for c in
       ["total_return", "cagr", "max_drawdown", "win_rate", "avg_trade_return", "exposure"]},
    "sharpe": st.column_config.NumberColumn("sharpe", format="%.2f"),
    "profit_factor": st.column_config.NumberColumn("profit_factor", format="%.2f"),
})

results = ss.get("bt_results", {})
if results:
    pick = st.selectbox("Bekijk aandeel", sorted(results))
    r = results[pick]
    fig = go.Figure(go.Scatter(x=r.equity.index, y=r.equity, name="Strategie", line=dict(color=BLUE, width=2)))
    base_layout(fig, f"{pick}: waarde van de strategie", height=300, yprefix="$", legend=False)
    st.plotly_chart(fig, width="stretch")

    sig = r.signals.iloc[-504:]
    pfig = go.Figure()
    pfig.add_trace(go.Scatter(x=sig.index, y=sig["close"], name="Koers", line=dict(color=BLUE, width=2)))
    pfig.add_trace(go.Scatter(x=sig.index, y=sig["sma_trend"], name="SMA200",
                              line=dict(color=GRAY, width=2, dash="dot")))
    if not r.trades.empty:
        tr = r.trades[r.trades["entry_date"] >= sig.index[0]]
        pfig.add_trace(go.Scatter(x=tr["entry_date"], y=tr["entry_price"], mode="markers", name="Koop",
                                  marker=dict(symbol="triangle-up", size=11, color=BLUE,
                                              line=dict(color="white", width=2))))
        pfig.add_trace(go.Scatter(x=tr["exit_date"], y=tr["exit_price"], mode="markers", name="Verkoop",
                                  marker=dict(symbol="triangle-down", size=11, color=ORANGE,
                                              line=dict(color="white", width=2)),
                                  text=tr["exit_reason"], hovertemplate="%{y:.2f} (%{text})"))
    base_layout(pfig, f"{pick}: laatste 2 jaar met trades", height=380)
    st.plotly_chart(pfig, width="stretch")
    with st.expander("Alle trades"):
        st.dataframe(r.trades, hide_index=True, width="stretch")
