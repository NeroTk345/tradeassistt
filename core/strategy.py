"""Mean-reversion pullback strategy (long only) for liquid large caps.

Signals are RAW: computed with information available at the close of bar t.
They must not be traded on bar t; the backtester and screener act on bar t+1.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import pandas as pd

from core.indicators import atr, rsi, sma


@dataclass(frozen=True)
class StrategyParams:
    trend_window: int = 200
    rsi_period: int = 2
    rsi_entry: float = 10.0
    exit_sma: int = 5
    atr_period: int = 14
    atr_stop_mult: float = 2.0
    max_hold_bars: int = 10
    min_avg_volume: float = 1_000_000  # liquidity filter (20-day average)

    def to_dict(self) -> dict:
        return asdict(self)


def generate_signals(df: pd.DataFrame, params: StrategyParams | None = None) -> pd.DataFrame:
    p = params or StrategyParams()
    out = df.copy()
    out["sma_trend"] = sma(out["close"], p.trend_window)
    out["sma_exit"] = sma(out["close"], p.exit_sma)
    out["rsi"] = rsi(out["close"], p.rsi_period)
    out["atr"] = atr(out, p.atr_period)
    out["avg_volume"] = out["volume"].rolling(20, min_periods=20).mean()

    in_trend = out["close"] > out["sma_trend"]
    pullback = out["rsi"] < p.rsi_entry
    liquid = out["avg_volume"] >= p.min_avg_volume
    ready = out[["sma_trend", "rsi", "atr", "avg_volume"]].notna().all(axis=1)

    out["entry_signal"] = (in_trend & pullback & liquid & ready).astype(bool)
    out["exit_signal"] = (out["close"] > out["sma_exit"]).fillna(False).astype(bool)
    out["stop_price"] = out["close"] - p.atr_stop_mult * out["atr"]
    return out
