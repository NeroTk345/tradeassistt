import streamlit as st

from ui.common import PROVIDER_LABELS, REC_LABELS, RATING_LABELS, get_services, kpis

svc = get_services()
ss = st.session_state
ss.setdefault("notes", {})

st.title("AI research")
provider = svc.settings.resolved_ai_provider
st.caption(f"Analist: **{PROVIDER_LABELS[provider]}**. De AI schrijft alleen uitleg en risico's. Hij ziet geen "
           "positiegroottes en kan niets kopen of verkopen.")
if provider == "mock":
    st.info("Geen AI-key ingesteld, dus je krijgt een regelgebaseerde notitie. Voor echte AI-analyses: "
            "zet een gratis GEMINI_API_KEY in de secrets (zie Info).", icon=":material/key:")

options = [h.ticker for h in svc.my_holdings()]
options += [s["ticker"] for s in (ss.get("setups") or []) if s["signal"] and s["ticker"] not in options]
c1, c2 = st.columns([2, 1])
picked = c1.selectbox("Kies uit je aandelen en signalen", options or ["AAPL"], index=0)
typed = c2.text_input("of typ een ticker", "")
ticker = (typed or picked).upper().strip()

if st.button(f"Analyseer {ticker}", type="primary", icon=":material/psychology:"):
    with st.spinner("Analyseren..."):
        try:
            setup = svc.analyze_ticker(ticker)["setup"]
            ss.notes[ticker] = svc.research(ticker, setup)
        except Exception as exc:
            st.error(f"Geen data voor {ticker}: {exc}")

note = ss.notes.get(ticker) or svc.store.latest(ticker)
if not note:
    st.stop()

if note.get("mode") == "mock":
    st.warning(f"Regelgebaseerde notitie: {note.get('mock_reason')}")
else:
    st.success(f"Gemaakt door {note.get('mode')} ({note.get('model')})")
kpis([("Advies", REC_LABELS[note["recommendation"]]), ("Risico", RATING_LABELS[note["risk_rating"]]),
      ("Zekerheid", RATING_LABELS[note["confidence"]])])
st.markdown(f"**Samenvatting.** {note['setup_summary']}")
a, b = st.columns(2)
for col, key, label in ((a, "bull_case", "Argumenten voor"), (b, "bear_case", "Argumenten tegen"),
                        (a, "key_risks", "Belangrijkste risico's"), (b, "event_risk_flags", "Gebeurtenissen")):
    with col:
        st.markdown(f"**{label}**")
        for item in note[key] or ["Geen."]:
            st.markdown(f"- {item}")
if note.get("headlines_used"):
    with st.expander("Gebruikte nieuwskoppen"):
        for h in note["headlines_used"]:
            st.markdown(f"- {h}")
st.caption("AI kan zich vergissen. Gebruik dit als tweede mening, niet als advies.")
