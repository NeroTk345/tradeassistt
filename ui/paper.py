import pandas as pd
import streamlit as st

from core import risk
from core.broker import BrokerError, RiskRejected
from ui.common import REC_LABELS, RATING_LABELS, get_services, kpis, money, pct, tone

svc = get_services()

st.title("Paper trading")
st.caption("Oefenen met $100.000 nepgeld. Tickets worden gevuld tegen de laatste slotkoers plus slippage. "
           "Niets gebeurt zonder jouw klik.")

pf = svc.portfolio()
acct = pf["account"]
kpis([
    ("Waarde", money(acct["equity"]), pct(acct["equity"] / acct["initial_equity"] - 1, 2, sign=True),
     tone(acct["equity"] - acct["initial_equity"])),
    ("Cash", money(acct["cash"])),
    ("Posities", f"{acct['open_positions']} / {risk.MAX_OPEN_POSITIONS}", f"{acct['pending_tickets']} wachtend"),
    ("Verlies vandaag", pct(acct["daily_drawdown"], 2), "stop bij 2%", "bad" if acct["kill_switch"] else None),
])
if acct["kill_switch"]:
    st.error("Dagverlies-stop actief: geen nieuwe tickets of goedkeuringen tot morgen.")
st.caption("Let op: op de gratis online server wordt het paper account gewist als de app herstart.")

st.subheader("Wachtende tickets")
pending = svc.broker.list_tickets("PENDING")
if not pending:
    st.info("Geen wachtende tickets. Maak er een vanuit een koopsignaal in de Screener.")
prices = svc.last_prices([t.ticker for t in pending])
for t in pending:
    px = prices.get(t.ticker)
    with st.container(border=True):
        st.markdown(f"**#{t.id} · KOOP {t.qty} {t.ticker}**")
        kpis([("Geplande instap", f"{t.entry_price:.2f}"), ("Stop", f"{t.stop_price:.2f}"),
              ("Max verlies", money(t.risk_amount, 2)), ("Vulprijs nu", f"{px:.2f}" if px else "-")])
        if t.rationale:
            st.caption(t.rationale)
        if t.ai_note:
            n = t.ai_note
            with st.expander(f"AI: {REC_LABELS.get(n['recommendation'])} · risico "
                             f"{RATING_LABELS.get(n['risk_rating'])} ({n.get('mode')})"):
                st.write(n["setup_summary"])
                for r in n["key_risks"]:
                    st.markdown(f"- {r}")
        a, b, _ = st.columns([1, 1, 2])
        if a.button("Goedkeuren (paper)", key=f"ap_{t.id}", type="primary", disabled=px is None,
                    icon=":material/check:"):
            try:
                f = svc.broker.approve_ticket(t.id, px, prices=svc._held_prices())
                st.toast(f"Gekocht: {f.qty} {f.ticker} @ {f.price:.2f}")
                st.rerun()
            except (RiskRejected, BrokerError) as exc:
                st.error(f"Niet uitgevoerd: {exc}")
        if b.button("Afwijzen", key=f"rj_{t.id}", icon=":material/close:"):
            svc.broker.reject_ticket(t.id)
            st.rerun()

st.subheader("Open posities")
if pf["stops_triggered"]:
    st.error(f"Stop geraakt: {', '.join(pf['stops_triggered'])}. De app verkoopt niet automatisch.")
if not pf["positions"]:
    st.info("Geen open posities.")
for p in pf["positions"]:
    with st.container(border=True):
        a, b = st.columns([3, 1])
        upnl = p["unrealized_pnl"]
        a.markdown(f"**{p['ticker']}** · {p['qty']} stuks · instap {p['avg_price']:.2f} · nu "
                   f"{p['last_price']:.2f} · stop {p['stop_price']:.2f}" if p["last_price"] else f"**{p['ticker']}**")
        a.markdown(f"Resultaat: **{'+' if upnl >= 0 else ''}{upnl:,.2f}**")
        if p["last_price"] and b.button("Verkopen", key=f"cl_{p['ticker']}", width="stretch"):
            f = svc.broker.close_position(p["ticker"], p["last_price"])
            st.toast(f"Verkocht {f.qty} {f.ticker}, resultaat {f.realized_pnl:,.2f}")
            st.rerun()

fills = svc.broker.list_fills()
history = [t.to_dict() for t in svc.broker.list_tickets() if t.status != "PENDING"]
if fills or history:
    with st.expander("Geschiedenis"):
        if fills:
            st.dataframe(pd.DataFrame([f.to_dict() for f in fills]), hide_index=True, width="stretch")
        if history:
            st.dataframe(pd.DataFrame(history).drop(columns=["ai_note"]), hide_index=True, width="stretch")
