import streamlit as st

from core import risk
from ui.common import PROVIDER_LABELS, get_services

svc = get_services()
s = svc.settings

st.title("Info")

st.subheader("Status")
st.markdown(f"""
- **Modus:** paper trading (alleen nepgeld)
- **Koersdata:** `{s.data_source}`
- **AI:** {PROVIDER_LABELS[s.resolved_ai_provider]}
- **Benchmark:** `{s.benchmark}`
""")

st.subheader("Gratis AI aanzetten (Google Gemini)")
st.markdown("""
1. Ga naar **aistudio.google.com**, log in met een Google-account en klik op **Get API key**. Geen creditcard nodig.
2. Kopieer de key.
3. In Streamlit Cloud: **Manage app → Settings → Secrets** en voeg toe:
   ```toml
   GEMINI_API_KEY = "jouw-key"
   ```
4. Opslaan. De app herstart vanzelf.

Let op: op de gratis tier mag Google je verzoeken gebruiken om hun modellen te verbeteren, en er zijn limieten
per minuut en per dag. Er gaan alleen koersgegevens en nieuwskoppen naartoe, geen persoonlijke gegevens.
Liever Claude? Zet `ANTHROPIC_API_KEY` (betaald) en eventueel `AI_PROVIDER = "claude"`.
""")

st.subheader("Risicoregels (vast ingebouwd)")
st.markdown(f"""
- Maximaal **{risk.MAX_RISK_PER_TRADE:.0%}** van je account op het spel per trade, gemeten tot de stop
- Maximaal **{risk.MAX_OPEN_POSITIONS}** posities tegelijk (wachtende tickets tellen mee)
- Bij **{risk.DAILY_LOSS_LIMIT:.0%}** verlies op een dag: geen nieuwe trades meer tot morgen
- Geen hefboom: een positie is nooit groter dan je account
- AI kan geen trades maken of goedkeuren; positiegrootte rekent de app zelf uit
""")

st.subheader("De strategie")
st.markdown("""
Kopen als een aandeel boven zijn 200-daags gemiddelde staat (stijgende trend) en de RSI(2) onder 10 zakt
(een paar dagen hard gedaald). Stop op 2× de gemiddelde dagbeweging (ATR) onder de koers. Verkopen zodra de
koers boven het 5-daags gemiddelde sluit, of na 10 dagen.
""")

st.subheader("Goed om te weten")
st.markdown("""
- **Opslag:** op de gratis server worden paper account en portfolio gewist bij een herstart. Je portfolio
  staat ook in de link (bladwijzer) en is te exporteren als CSV.
- **Koersen** komen van Yahoo Finance via yfinance: slotkoersen, geen live data. Yahoo blokkeert soms servers.
- **Backtests** zijn een benadering. Een backtest van je huidige aandelen is altijd te optimistisch, omdat je ze
  achteraf gekozen hebt.
- **Geen beleggingsadvies.**
""")
