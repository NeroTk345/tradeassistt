"""Shared UI helpers: services singleton, styling, KPI cards, charts, formatting."""
from __future__ import annotations

import html
import math

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from core.services import Services

# categorical slots 1-2 + recessive neutral (validated reference palette)
BLUE, ORANGE, GRAY = "#257de0", "#f47230", "#8c8c8c"
GOOD, BAD = "#008a17", "#c73a3b"

REC_LABELS = {"proceed_to_review": "Kan beoordeeld worden", "caution": "Voorzichtig", "avoid": "Vermijden"}
RATING_LABELS = {"low": "Laag", "medium": "Middel", "high": "Hoog"}
PROVIDER_LABELS = {"gemini": "Google Gemini (gratis)", "claude": "Claude", "mock": "Regelgebaseerd (geen AI-key)"}

CSS = """
<style>
.block-container {padding-top: 2.2rem; max-width: 1180px;}
footer {visibility: hidden;}
h1, h2, h3 {letter-spacing: -0.01em;}
.ta-hero {padding: 1.4rem 1.5rem; border-radius: 16px; margin-bottom: 1.2rem;
  background: linear-gradient(135deg, #0f2a4a 0%, #1d4f8c 60%, #257de0 100%); color: #fff;}
.ta-hero h1 {color: #fff; font-size: 1.9rem; margin: 0 0 .3rem 0; padding: 0;}
.ta-hero p {color: #dbe7f6; margin: 0; font-size: 1rem; line-height: 1.45;}
.ta-chips {display: flex; flex-wrap: wrap; gap: 6px; margin-top: .9rem;}
.ta-chip {font-size: .74rem; padding: 3px 10px; border-radius: 999px; background: rgba(255,255,255,.14);
  color: #fff; border: 1px solid rgba(255,255,255,.25); white-space: nowrap;}
.ta-chip.light {background: #f4f6f9; color: #333; border-color: #e3e6eb;}
.ta-kpis {display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin: .3rem 0 1rem;}
.ta-kpi {border: 1px solid #e6e8ec; border-radius: 12px; padding: 10px 14px; background: #fff;}
.ta-kpi .l {font-size: .72rem; color: #666; text-transform: uppercase; letter-spacing: .04em;}
.ta-kpi .v {font-size: 1.3rem; font-weight: 650; color: #191919; margin-top: 2px; line-height: 1.25;}
.ta-kpi .s {font-size: .78rem; color: #666; margin-top: 1px;}
.ta-kpi .s.good {color: #008a17;} .ta-kpi .s.bad {color: #c73a3b;}
.ta-step {font-size: .9rem; color: #444; line-height: 1.5;}
.ta-step b {color: #191919;}
.ta-muted {color: #666; font-size: .85rem;}
.ta-signal {font-size: .95rem; line-height: 1.5;}
@media (max-width: 640px) {
  .block-container {padding-left: .8rem; padding-right: .8rem; padding-top: 1.2rem;}
  .ta-hero {padding: 1.1rem 1.1rem;} .ta-hero h1 {font-size: 1.5rem;}
  .ta-kpis {grid-template-columns: repeat(2, minmax(0, 1fr));}
  .ta-kpi .v {font-size: 1.1rem;}
}
</style>
"""


@st.cache_resource
def get_services() -> Services:
    return Services()


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


def esc(x) -> str:
    return html.escape(str(x))


def money(v, decimals: int = 0) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "-"
    return f"${v:,.{decimals}f}"


def pct(v, decimals: int = 1, sign: bool = False) -> str:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return "-"
    return f"{v:+.{decimals}%}" if sign else f"{v:.{decimals}%}"


def kpis(items: list[tuple]) -> None:
    """items: (label, value, sub=None, tone=None) where tone in {None, 'good', 'bad'}."""
    cards = []
    for it in items:
        label, value = it[0], it[1]
        sub = it[2] if len(it) > 2 else None
        tone = it[3] if len(it) > 3 else None
        sub_html = f'<div class="s {tone or ""}">{esc(sub)}</div>' if sub else ""
        cards.append(f'<div class="ta-kpi"><div class="l">{esc(label)}</div>'
                     f'<div class="v">{esc(value)}</div>{sub_html}</div>')
    st.markdown(f'<div class="ta-kpis">{"".join(cards)}</div>', unsafe_allow_html=True)


def tone(v) -> str | None:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return "good" if v > 0 else "bad" if v < 0 else None


def chips(labels: list[str], light: bool = False) -> str:
    cls = "ta-chip light" if light else "ta-chip"
    return '<div class="ta-chips">' + "".join(f'<span class="{cls}">{esc(x)}</span>' for x in labels) + "</div>"


def status_chips(svc: Services) -> list[str]:
    s = svc.settings
    return ["Paper trading", f"Data: {s.data_source}", f"AI: {PROVIDER_LABELS[s.resolved_ai_provider]}"]


def synthetic_warning(svc: Services) -> None:
    if svc.settings.data_source != "yfinance":
        st.warning(f"DATA_SOURCE={svc.settings.data_source}: resultaten kunnen SYNTHETISCHE (nep) koersen "
                   "gebruiken. Kijk naar de kolom data_source.", icon="⚠️")


def base_layout(fig: go.Figure, title: str | None = None, height: int = 340, yprefix: str = "",
                yformat: str | None = None, legend: bool = True) -> go.Figure:
    fig.update_layout(
        title=dict(text=title, font=dict(size=15)) if title else None,
        height=height, margin=dict(l=8, r=8, t=44 if title else 12, b=8),
        hovermode="x unified", template="plotly_white", showlegend=legend,
        legend=dict(orientation="h", y=1.02, x=1, xanchor="right", yanchor="bottom"),
        font=dict(family="sans-serif", size=12, color="#333"),
    )
    fig.update_xaxes(showgrid=False, linecolor="#d9dce1")
    fig.update_yaxes(gridcolor="#eef0f3", zeroline=False, tickprefix=yprefix, tickformat=yformat)
    return fig


def to_df(rows) -> pd.DataFrame:
    return pd.DataFrame(rows)


def universe(svc: Services) -> list[str]:
    ss = st.session_state
    if "universe" not in ss:
        ss.universe = list(svc.settings.universe)
    return ss.universe
