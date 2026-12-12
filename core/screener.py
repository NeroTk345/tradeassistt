"""Screener: run the strategy on a universe and return today's setups (deterministic)."""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import Callable

import pandas as pd

from core.risk import MAX_RISK_PER_TRADE, position_size
from core.strategy import StrategyParams, generate_signals

log = logging.getLogger(__name__)


@dataclass
class Setup:
    ticker: str
    as_of: str
    signal: bool
    close: float
    rsi: float
    sma_trend: float
    atr: float
    trend_ok: bool
    stop_price: float
    stop_distance_pct: float
    preview_qty: int
    preview_risk: float
    data_source: str
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def screen_ticker(df: pd.DataFrame, ticker: str, equity: float, params: StrategyParams | None = None) -> Setup:
    sig = generate_signals(df, params)
    last = sig.iloc[-1]
    close, stop = float(last["close"]), float(last["stop_price"])
    # Preview only: the real size is recomputed by the broker when a ticket is created.
    qty = position_size(equity, close, stop, MAX_RISK_PER_TRADE)
    return Setup(
        ticker=ticker,
        as_of=str(sig.index[-1].date()),
        signal=bool(last["entry_signal"]),
        close=round(close, 4),
        rsi=round(float(last["rsi"]), 2),
        sma_trend=round(float(last["sma_trend"]), 4),
        atr=round(float(last["atr"]), 4),
        trend_ok=bool(last["close"] > last["sma_trend"]),
        stop_price=round(stop, 4),
        stop_distance_pct=round((close - stop) / close, 4),
        preview_qty=qty,
        preview_risk=round(qty * (close - stop), 2),
        data_source=df.attrs.get("data_source", "unknown"),
    )


def run_screener(
    tickers: list[str],
    load: Callable[[str], pd.DataFrame],
    equity: float,
    params: StrategyParams | None = None,
) -> list[Setup]:
    """Signals first, then by lowest RSI. Tickers that fail to load are returned with ``error`` set."""
    out: list[Setup] = []
    for t in tickers:
        try:
            out.append(screen_ticker(load(t), t, equity, params))
        except Exception as exc:
            log.warning("screener failed for %s: %s", t, exc)
            out.append(Setup(t, "", False, 0, 0, 0, 0, False, 0, 0, 0, 0, "none", error=str(exc)))
    return sorted(out, key=lambda s: (s.error is not None, not s.signal, s.rsi))
