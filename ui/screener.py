import pandas as pd
import streamlit as st

from core.broker import RiskRejected
from ui.common import REC_LABELS, RATING_LABELS, esc, get_services, money, synthetic_warning, universe

svc = get_services()
ss = st.session_state
ss.setdefault("notes", {})

st.title("Screener")
st.caption("Zoekt aandelen boven hun 200-daags gemiddelde die de laatste dagen hard gezakt zijn (RSI(2) < 10). "
           "Signalen gelden voor de volgende opening.")
synthetic_warning(svc)

with st.expander("Welke aandelen scannen?", icon=":material/tune:"):
    txt = st.text_area("Tickers, gescheiden door komma's", ", ".join(universe(svc)), height=90)
    include_mine = st.checkbox("Ook mijn eigen aandelen meenemen", value=True)
    if st.button("Lijst opslaan"):
        ss.universe = [t.strip().upper() for t in txt.replace("\n", ",").split(",") if t.strip()]
        ss.setups = None
        st.rerun()

tickers = list(universe(svc))
if include_mine:
    tickers += [h.ticker for h in svc.my_holdings() if h.ticker not in tickers]

if st.button(f"Scan {len(tickers)} aandelen", type="primary", icon=":material/radar:"):
    with st.spinner("Scannen..."):
        ss.setups = svc.screener(tickers)

setups = ss.get("setups")
if setups is None:
    st.info("Klik op Scan om te beginnen.")
    st.stop()

signals = [s for s in setups if s["signal"]]
errors = [s for s in setups if s["error"]]
st.markdown(f"**{len(signals)}** koopsignaal(en) in {len(setups) - len(errors)} aandelen"
            + (f", {len(errors)} zonder data" if errors else "") + ".")

for s in signals:
    tk = s["ticker"]
    note = ss.notes.get(tk)
    with st.container(border=True):
        a, b = st.columns([3, 2])
        a.markdown(
            f'<div class="ta-signal"><b style="font-size:1.1rem">{esc(tk)}</b> &nbsp; koers {s["close"]:.2f} · '
            f'RSI(2) {s["rsi"]:.1f}<br><span class="ta-muted">Stop {s["stop_price"]:.2f} '
            f'({s["stop_distance_pct"]:.1%} lager) · voorstel {s["preview_qty"]} stuks · max verlies '
            f'{money(s["preview_risk"])}</span></div>', unsafe_allow_html=True)
        if note:
            a.caption(f"AI: {REC_LABELS[note['recommendation']]} · risico {RATING_LABELS[note['risk_rating']]} "
                      f"({note['mode']})")
        x, y = b.columns(2)
        if x.button("AI research", key=f"res_{tk}", icon=":material/psychology:", width="stretch"):
            with st.spinner(f"{tk} analyseren..."):
                ss.notes[tk] = svc.research(tk, s)
            st.rerun()
        if y.button("Maak ticket", key=f"tix_{tk}", type="primary", icon=":material/add:", width="stretch"):
            try:
                t = svc.create_ticket_from_setup(s, note)
                st.success(f"Ticket #{t.id}: KOOP {t.qty} {t.ticker}, max verlies {money(t.risk_amount, 2)}. "
                           "Keur goed onder Paper trading.")
            except (RiskRejected, ValueError) as exc:
                st.error(f"Geweigerd door de risicoregels: {exc}")

with st.expander("Alle resultaten", expanded=not signals):
    df = pd.DataFrame(setups)[["ticker", "signal", "close", "rsi", "trend_ok", "sma_trend", "stop_price",
                               "stop_distance_pct", "preview_qty", "data_source", "error"]]
    st.dataframe(df, hide_index=True, width="stretch", column_config={
        "ticker": "Ticker", "signal": st.column_config.CheckboxColumn("Signaal"),
        "close": st.column_config.NumberColumn("Koers", format="%.2f"),
        "rsi": st.column_config.NumberColumn("RSI(2)", format="%.1f"),
        "trend_ok": st.column_config.CheckboxColumn("Uptrend"),
        "sma_trend": st.column_config.NumberColumn("SMA200", format="%.2f"),
        "stop_price": st.column_config.NumberColumn("Stop", format="%.2f"),
        "stop_distance_pct": st.column_config.NumberColumn("Stop-afstand", format="percent"),
        "preview_qty": "Stuks", "data_source": "Data", "error": "Fout"})
