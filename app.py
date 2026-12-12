"""TradeAssist: Streamlit entry point (paper trading only).

Run:  streamlit run app.py
"""
from __future__ import annotations

import streamlit as st

from core.portfolio import deserialize
from ui.common import get_services, inject_css

st.set_page_config(page_title="TradeAssist", page_icon="📈", layout="wide", initial_sidebar_state="collapsed")
inject_css()

svc = get_services()
if not svc.settings.paper_trading:
    st.error("PAPER_TRADING=false wordt niet ondersteund. Zet PAPER_TRADING=true en herstart.")
    st.stop()

# Restore holdings from a bookmarked link (?p=AAPL:10:150,MSFT:5) when the server lost its database.
if "p" in st.query_params and not svc.holdings.load():
    try:
        restored = deserialize(st.query_params["p"])
        if restored:
            svc.holdings.save(restored)
    except ValueError:
        pass

pages = [
    st.Page("ui/home.py", title="Home", icon=":material/home:", url_path="home", default=True),
    st.Page("ui/my_portfolio.py", title="Mijn portfolio", icon=":material/account_balance_wallet:",
            url_path="mijn-portfolio"),
    st.Page("ui/screener.py", title="Screener", icon=":material/radar:", url_path="screener"),
    st.Page("ui/strategy.py", title="Strategie-backtest", icon=":material/query_stats:", url_path="backtest"),
    st.Page("ui/paper.py", title="Paper trading", icon=":material/receipt_long:", url_path="paper-trading"),
    st.Page("ui/research.py", title="AI research", icon=":material/psychology:", url_path="research"),
    st.Page("ui/info.py", title="Info", icon=":material/info:", url_path="info"),
]
st.navigation(pages, position="top").run()
