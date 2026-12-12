import streamlit as st

from core import risk
from ui.common import (chips, esc, get_services, kpis, money, pct, status_chips, synthetic_warning, tone,
                       universe)

svc = get_services()
ss = st.session_state

st.markdown(
    '<div class="ta-hero"><h1>TradeAssist</h1>'
    "<p>Onderzoek aandelen, test strategieën op historische data en oefen met paper trades. "
    "Alle berekeningen zijn vaste regels; AI geeft alleen uitleg en jij keurt elke trade zelf goed.</p>"
    + chips(status_chips(svc)) + "</div>",
    unsafe_allow_html=True,
)
synthetic_warning(svc)

pf = svc.portfolio()
acct = pf["account"]
hv = svc.holdings_view()
kpis([
    ("Mijn portfolio", money(hv["total_value"]) if hv["holdings"] else "Leeg",
     f"{len(hv['holdings'])} aandelen" if hv["holdings"] else "Voeg je aandelen toe"),
    ("Paper account", money(acct["equity"]), pct(acct["equity"] / acct["initial_equity"] - 1, 2, sign=True),
     tone(acct["equity"] - acct["initial_equity"])),
    ("Paper posities", f"{acct['open_positions']} / {risk.MAX_OPEN_POSITIONS}",
     f"{acct['pending_tickets']} wachtend"),
    ("Dagverlies-stop", "ACTIEF" if acct["kill_switch"] else "OK", f"{pct(acct['daily_drawdown'], 2)} van max 2%",
     "bad" if acct["kill_switch"] else None),
])

if pf["stops_triggered"]:
    st.error(f"Stop geraakt bij de laatste slotkoers: {', '.join(pf['stops_triggered'])}. Bekijk Paper trading.")

left, right = st.columns([3, 2], gap="large")

with left:
    st.subheader("Signalen vandaag")
    st.caption("Grote aandelen in een stijgende trend die net hard gezakt zijn (RSI(2) < 10 boven de 200-daags "
               "gemiddelde). Instap op de volgende opening.")
    if st.button("Scan de markt", type="primary", icon=":material/radar:"):
        with st.spinner("Koersen ophalen en scannen..."):
            ss.setups = svc.screener(universe(svc))
    setups = ss.get("setups")
    if setups is None:
        st.info("Nog niet gescand vandaag. De eerste scan duurt 10 tot 30 seconden.")
    else:
        sig = [s for s in setups if s["signal"]]
        errs = [s for s in setups if s["error"]]
        if errs and len(errs) == len(setups):
            st.error("Geen koersdata ontvangen. De databron is mogelijk geblokkeerd. Zie Info.")
        elif not sig:
            st.success(f"Geen signalen in {len(setups) - len(errs)} aandelen. Dat is normaal: de strategie "
                       "is kieskeurig. Dichtst bij een signaal:")
            near = sorted([s for s in setups if not s["error"] and s["trend_ok"]], key=lambda s: s["rsi"])[:3]
            for s in near:
                st.markdown(f'<div class="ta-signal"><b>{esc(s["ticker"])}</b> · RSI(2) {s["rsi"]:.1f} · '
                            f'koers {s["close"]:.2f}</div>', unsafe_allow_html=True)
        else:
            for s in sig:
                with st.container(border=True):
                    st.markdown(
                        f'<div class="ta-signal"><b>{esc(s["ticker"])}</b> · koers {s["close"]:.2f} · '
                        f'RSI(2) {s["rsi"]:.1f}<br><span class="ta-muted">Stop {s["stop_price"]:.2f} '
                        f'({s["stop_distance_pct"]:.1%}) · voorstel {s["preview_qty"]} stuks, risico '
                        f'{money(s["preview_risk"])}</span></div>', unsafe_allow_html=True)
            st.page_link("ui/screener.py", label="Naar de screener om een ticket te maken", icon=":material/arrow_forward:")

with right:
    st.subheader("Snel naar")
    with st.container(border=True):
        st.page_link("ui/my_portfolio.py", label="Mijn portfolio en backtest", icon=":material/account_balance_wallet:")
        st.caption("Voer je aandelen in en zie hoe deze mix het de afgelopen jaren deed versus de S&P 500.")
    with st.container(border=True):
        st.page_link("ui/strategy.py", label="Strategie-backtest", icon=":material/query_stats:")
        st.caption("Hoe deed de pullback-strategie het historisch, inclusief kosten?")
    with st.container(border=True):
        st.page_link("ui/paper.py", label="Paper trading", icon=":material/receipt_long:")
        st.caption("Keur tickets goed, volg posities en resultaat met nepgeld.")
    with st.container(border=True):
        st.page_link("ui/research.py", label="AI research", icon=":material/psychology:")
        st.caption("Korte risico-analyse per aandeel, in het Nederlands.")

st.divider()
st.subheader("Zo werkt het")
c1, c2, c3 = st.columns(3)
c1.markdown('<div class="ta-step"><b>1. Scannen.</b> De screener zoekt elke dag naar tijdelijke dips in '
            "sterke aandelen. Puur rekenregels, geen AI.</div>", unsafe_allow_html=True)
c2.markdown('<div class="ta-step"><b>2. Beoordelen.</b> AI vat de risico\'s samen. De app rekent zelf de '
            "positiegrootte uit: maximaal 1% van je account op het spel.</div>", unsafe_allow_html=True)
c3.markdown('<div class="ta-step"><b>3. Zelf beslissen.</b> Niets gebeurt zonder jouw klik op '
            "Goedkeuren. Alles is paper trading met nepgeld.</div>", unsafe_allow_html=True)
st.caption("Geen beleggingsadvies. Resultaten uit het verleden zeggen niets over de toekomst.")
