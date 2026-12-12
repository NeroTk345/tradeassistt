import io

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from core.portfolio import normalize_holdings, serialize
from core.screener import screen_ticker
from ui.common import (BLUE, GRAY, ORANGE, base_layout, esc, get_services, kpis, money, pct, synthetic_warning,
                       tone)

svc = get_services()
ss = st.session_state

st.title("Mijn portfolio")
st.caption("Vul in welke aandelen je hebt. De app berekent de waarde, laat zien hoe gespreid je bent en test hoe "
           "deze mix het in het verleden deed. Er wordt niets gekocht of verkocht.")
synthetic_warning(svc)

# ------------------------------------------------------------------ editor
holdings = svc.my_holdings()
start_rows = [h.to_dict() for h in holdings] or [{"ticker": "AAPL", "shares": 10.0, "cost_basis": None},
                                                 {"ticker": "MSFT", "shares": 5.0, "cost_basis": None}]
with st.expander("Aandelen invoeren of wijzigen", expanded=not holdings, icon=":material/edit:"):
    st.caption("Gebruik de Amerikaanse ticker (AAPL, MSFT, ASML). Europese aandelen met beurs-achtervoegsel, "
               "bijvoorbeeld ASML.AS of SHELL.AS. Aankoopprijs is optioneel, per aandeel.")
    edited = st.data_editor(
        pd.DataFrame(start_rows, columns=["ticker", "shares", "cost_basis"]),
        num_rows="dynamic", hide_index=True, width="stretch", key="holdings_editor",
        column_config={
            "ticker": st.column_config.TextColumn("Ticker", required=True, max_chars=15),
            "shares": st.column_config.NumberColumn("Aantal", min_value=0.0, step=1.0, format="%.4g", required=True),
            "cost_basis": st.column_config.NumberColumn("Aankoopprijs", min_value=0.0, format="%.2f"),
        },
    )
    c1, c2, c3 = st.columns([1, 1, 2])
    if c1.button("Opslaan", type="primary", icon=":material/save:"):
        try:
            hs = normalize_holdings(edited.to_dict(orient="records"))
            bad = []
            with st.spinner("Tickers controleren..."):
                for h in hs:
                    try:
                        svc.load(h.ticker)
                    except Exception:
                        bad.append(h.ticker)
            if bad:
                st.error(f"Geen koersdata gevonden voor: {', '.join(bad)}. Controleer de ticker.")
            else:
                svc.holdings.save(hs)
                st.query_params["p"] = serialize(hs)
                ss.pop("pbt", None)
                st.rerun()
        except ValueError as exc:
            st.error(str(exc))
    if holdings:
        csv = pd.DataFrame([h.to_dict() for h in holdings]).to_csv(index=False).encode()
        c2.download_button("CSV", csv, "portfolio.csv", "text/csv", icon=":material/download:")
    up = c3.file_uploader("CSV importeren", type="csv", label_visibility="collapsed")
    if up is not None and st.button("Importeer CSV"):
        try:
            df = pd.read_csv(io.BytesIO(up.getvalue()))
            df.columns = [c.strip().lower() for c in df.columns]
            hs = normalize_holdings(df.to_dict(orient="records"))
            svc.holdings.save(hs)
            st.query_params["p"] = serialize(hs)
            st.rerun()
        except Exception as exc:
            st.error(f"CSV niet gelezen: {exc}. Verwacht kolommen ticker, shares, cost_basis.")

if not holdings:
    st.info("Voeg hierboven je aandelen toe en klik op Opslaan.")
    st.stop()

st.query_params["p"] = serialize(holdings)
st.caption("Tip: bewaar de link in je adresbalk als bladwijzer. Je portfolio staat in die link, dus je raakt het "
           "niet kwijt als de server herstart.")

# ------------------------------------------------------------------ overview
hv = svc.holdings_view()
val = hv["valuation"]
total_cost = val["cost"].sum(skipna=True) if val["cost"].notna().any() else None
cost_known = val["cost"].notna()
pnl = (val.loc[cost_known, "value"].sum() - val.loc[cost_known, "cost"].sum()) if cost_known.any() else None
top_w = float(val["weight"].max()) if val["weight"].notna().any() else 0.0
kpis([
    ("Waarde", money(hv["total_value"]), "op laatste slotkoers"),
    ("Winst / verlies", money(pnl) if pnl is not None else "-",
     pct(pnl / val.loc[cost_known, "cost"].sum(), 1, sign=True) if pnl is not None else "vul aankoopprijs in",
     tone(pnl)),
    ("Aantal aandelen", str(len(val))),
    ("Grootste positie", pct(top_w, 0), esc(val.iloc[0]["ticker"]) if len(val) else ""),
])
if hv["missing"]:
    st.warning(f"Geen actuele koers voor: {', '.join(hv['missing'])}")

warn = []
if top_w > 0.25:
    warn.append(f"{val.iloc[0]['ticker']} is {top_w:.0%} van je portfolio. Boven 25% in één aandeel is een fors "
                "concentratierisico.")
if len(val) < 5:
    warn.append("Minder dan 5 aandelen: één slecht kwartaal van één bedrijf weegt zwaar.")
for w in warn:
    st.warning(w, icon=":material/pie_chart:")

left, right = st.columns([3, 2], gap="large")
with left:
    # today's strategy state per holding (deterministic, same rules as the screener)
    rows = []
    for _, r in val.iterrows():
        state = "-"
        try:
            s = screen_ticker(svc.load(r["ticker"]), r["ticker"], svc.broker.get_account().equity)
            state = "Koopsignaal" if s.signal else ("Uptrend" if s.trend_ok else "Downtrend")
        except Exception:
            pass
        rows.append({"Ticker": r["ticker"], "Aantal": r["shares"], "Koers": r["last_price"], "Waarde": r["value"],
                     "Gewicht": r["weight"], "Aankoop": r["cost_basis"], "W/V %": r["pnl_pct"], "Trend": state})
    st.dataframe(
        pd.DataFrame(rows), hide_index=True, width="stretch",
        column_order=["Ticker", "Trend", "Waarde", "Gewicht", "W/V %", "Aantal", "Koers", "Aankoop"],
        column_config={
            "Ticker": st.column_config.TextColumn(width="small"),
            "Trend": st.column_config.TextColumn(width="small"),
            "Aantal": st.column_config.NumberColumn(format="%.4g", width="small"),
            "Koers": st.column_config.NumberColumn(format="%.2f"),
            "Waarde": st.column_config.NumberColumn(format="$%.0f"),
            "Gewicht": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1, width="small"),
            "Aankoop": st.column_config.NumberColumn(format="%.2f"),
            "W/V %": st.column_config.NumberColumn(format="percent"),
        },
    )
    st.caption("Trend: koers boven (uptrend) of onder (downtrend) het 200-daags gemiddelde. "
               "Koopsignaal: de pullback-regel van de screener.")
with right:
    wv = val.dropna(subset=["weight"]).sort_values("weight")
    fig = go.Figure(go.Bar(x=wv["weight"], y=wv["ticker"], orientation="h", marker_color=BLUE,
                           text=[f"{w:.0%}" for w in wv["weight"]], textposition="outside",
                           hovertemplate="%{y}: %{x:.1%}<extra></extra>"))
    base_layout(fig, "Verdeling", height=max(220, 34 * len(wv) + 70), yformat=None, legend=False)
    fig.update_xaxes(tickformat=".0%", showticklabels=False, range=[0, float(wv["weight"].max()) * 1.25])
    fig.update_layout(hovermode="closest")
    st.plotly_chart(fig, width="stretch")

# ------------------------------------------------------------------ backtest
st.divider()
st.subheader("Hoe deed deze mix het in het verleden?")
st.caption(f"Simulatie: je huidige verdeling aangehouden vanaf het startmoment, vergeleken met "
           f"{svc.settings.benchmark} (S&P 500 ETF). Koersen inclusief dividend.")
c1, c2, c3 = st.columns([1, 1, 1])
years = c1.selectbox("Periode", [1, 3, 5, 10], index=2, format_func=lambda y: f"{y} jaar")
rebal = c2.radio("Herbalanceren", ["none", "monthly"], horizontal=True,
                 format_func=lambda x: "Nooit (kopen en houden)" if x == "none" else "Maandelijks")
c3.write("")
run = c3.button("Backtest mijn portfolio", type="primary", icon=":material/play_arrow:")
if run:
    with st.spinner("Historische koersen ophalen..."):
        try:
            ss.pbt = (svc.holdings_backtest(years, rebal), years, rebal)
        except Exception as exc:
            st.error(f"Backtest mislukt: {exc}")

if ss.get("pbt"):
    (res, errors), y_used, r_used = ss.pbt
    m, bm = res.metrics, res.benchmark_metrics or {}
    st.warning("Let op hindsight bias: je kiest deze aandelen vandaag, met kennis van hoe ze het gedaan hebben. "
               "Een backtest van je huidige portfolio ziet er daardoor altijd beter uit dan het in het echt was.",
               icon=":material/visibility:")
    if res.dropped:
        st.info(f"Niet meegenomen (te weinig data): {', '.join(res.dropped)}")
    if res.start > res.end - pd.DateOffset(years=y_used) + pd.Timedelta(days=10):
        st.info(f"Periode ingekort tot {res.start.date()} omdat niet alle aandelen langer bestaan.")
    diff = m["cagr"] - bm.get("cagr", 0) if bm else None
    kpis([
        ("Rendement per jaar", pct(m["cagr"], 1, sign=True),
         f"{svc.settings.benchmark}: {pct(bm.get('cagr'), 1, sign=True)}" if bm else None, tone(m["cagr"])),
        ("Totaal rendement", pct(m["total_return"], 0, sign=True),
         f"{svc.settings.benchmark}: {pct(bm.get('total_return'), 0, sign=True)}" if bm else None),
        ("Grootste daling", pct(m["max_drawdown"], 0),
         f"{svc.settings.benchmark}: {pct(bm.get('max_drawdown'), 0)}" if bm else None, "bad"),
        ("Beweeglijkheid", pct(m["volatility"], 0), f"{svc.settings.benchmark}: {pct(bm.get('volatility'), 0)}"
         if bm else "per jaar"),
        ("Sharpe", f"{m['sharpe']:.2f}", f"{svc.settings.benchmark}: {bm.get('sharpe', 0):.2f}" if bm else None),
        ("Beta", f"{m['beta']:.2f}" if "beta" in m else "-", "1.0 = beweegt als de markt"),
    ])
    if diff is not None:
        word = "beter" if diff > 0 else "slechter"
        st.markdown(f"Over {res.start.date()} tot {res.end.date()} deed je mix het **{abs(diff):.1%} per jaar "
                    f"{word}** dan {svc.settings.benchmark}.")

    fig = go.Figure()
    fig.add_trace(go.Scatter(x=res.value.index, y=res.value, name="Mijn portfolio", line=dict(color=BLUE, width=2)))
    if res.benchmark is not None:
        fig.add_trace(go.Scatter(x=res.benchmark.index, y=res.benchmark, name=svc.settings.benchmark,
                                 line=dict(color=ORANGE, width=2)))
    base_layout(fig, "Waardeverloop (zelfde startbedrag)", height=360, yprefix="$")
    st.plotly_chart(fig, width="stretch")

    dd = res.value / res.value.cummax() - 1
    dfig = go.Figure(go.Scatter(x=dd.index, y=dd, name="Daling vanaf top", fill="tozeroy",
                                line=dict(color=BLUE, width=1.5), fillcolor="rgba(37,125,224,0.15)"))
    if res.benchmark is not None:
        bdd = res.benchmark / res.benchmark.cummax() - 1
        dfig.add_trace(go.Scatter(x=bdd.index, y=bdd, name=svc.settings.benchmark,
                                  line=dict(color=GRAY, width=1.5, dash="dot")))
    base_layout(dfig, "Daling vanaf de top", height=240, yformat=".0%")
    st.plotly_chart(dfig, width="stretch")

    per = res.per_holding.rename(columns={"ticker": "Ticker", "weight": "Gewicht", "total_return": "Rendement",
                                          "cagr": "Per jaar", "max_drawdown": "Max daling",
                                          "contribution": "Bijdrage"})
    st.dataframe(per, hide_index=True, width="stretch", column_config={
        c: st.column_config.NumberColumn(format="percent") for c in
        ["Gewicht", "Rendement", "Per jaar", "Max daling", "Bijdrage"]})
    st.caption("Bijdrage: hoeveel procentpunt elk aandeel aan het totale rendement toevoegde.")

# ------------------------------------------------------------------ strategy on my holdings
with st.expander("Pullback-strategie testen op mijn aandelen", icon=":material/query_stats:"):
    st.caption("Wat als je deze aandelen niet had vastgehouden maar alleen de dips had gekocht met de "
               "strategie van de screener? Elk aandeel wordt los getest, met kosten.")
    if st.button("Test strategie"):
        with st.spinner("Backtesten..."):
            ss.hstrat = svc.backtest([h.ticker for h in holdings], years=6, save=False)
    if ss.get("hstrat"):
        bt = ss.hstrat
        per = pd.DataFrame(bt["per_ticker"])[["ticker", "total_return", "cagr", "max_drawdown", "win_rate",
                                              "num_trades", "exposure"]]
        st.dataframe(per, hide_index=True, width="stretch", column_config={
            c: st.column_config.NumberColumn(format="percent") for c in
            ["total_return", "cagr", "max_drawdown", "win_rate", "exposure"]})
        st.caption("Exposure: deel van de tijd dat de strategie in het aandeel zat. Een laag rendement bij lage "
                   "exposure betekent vooral veel tijd in cash.")
