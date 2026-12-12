"""Price data: yfinance with on-disk cache, plus a deterministic synthetic generator.

Every frame returned has columns [open, high, low, close, volume], a tz-naive
DatetimeIndex sorted ascending, and ``df.attrs["data_source"]`` set to
"yfinance" or "synthetic" so callers can never confuse fake data with real data.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from core.config import PROJECT_ROOT

log = logging.getLogger(__name__)
CACHE_DIR = PROJECT_ROOT / "data" / "cache"
COLUMNS = ["open", "high", "low", "close", "volume"]


class DataUnavailable(RuntimeError):
    pass


def _normalize(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    df = df.rename(columns=str.lower)
    if "adj close" in df.columns:
        df = df.drop(columns=["adj close"])
    missing = [c for c in COLUMNS if c not in df.columns]
    if missing:
        raise DataUnavailable(f"missing columns {missing}")
    df = df[COLUMNS].astype(float).dropna()
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    df.index = idx.normalize()
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df


def synthetic_ohlcv(ticker: str, bars: int = 1500, end: date | None = None, seed: int | None = None) -> pd.DataFrame:
    """Deterministic GBM-style OHLCV with mean-reverting noise. Same ticker -> same series."""
    if seed is None:
        seed = int(hashlib.sha256(ticker.upper().encode()).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed)
    end = end or date(2026, 12, 11)
    idx = pd.bdate_range(end=pd.Timestamp(end), periods=bars)
    drift = 0.0004
    vol = 0.012 + (seed % 7) * 0.002
    rets = rng.normal(drift, vol, bars)
    close = 50 * (1 + (seed % 20)) * np.exp(np.cumsum(rets))
    open_ = close * np.exp(rng.normal(0, vol / 3, bars))
    open_[1:] = close[:-1] * np.exp(rng.normal(0, vol / 3, bars - 1))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, vol / 2, bars)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, vol / 2, bars)))
    volume = rng.integers(2_000_000, 20_000_000, bars).astype(float)
    df = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": volume}, index=idx)
    df.attrs["data_source"] = "synthetic"
    return df


def _cache_path(ticker: str, years: int) -> Path:
    return CACHE_DIR / f"{ticker.upper()}_{years}y_{date.today().isoformat()}.csv"


def fetch_yfinance(ticker: str, years: int = 6) -> pd.DataFrame:
    path = _cache_path(ticker, years)
    if path.exists():
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        df = _normalize(df)
        df.attrs["data_source"] = "yfinance"
        return df
    import yfinance as yf  # local import: keeps tests/offline use fast

    start = (datetime.now() - timedelta(days=365 * years + 10)).date()
    try:
        raw = yf.download(ticker, start=start.isoformat(), auto_adjust=True, progress=False, threads=False)
    except Exception as exc:  # network, rate limit, parsing
        raise DataUnavailable(f"yfinance failed for {ticker}: {exc}") from exc
    if raw is None or raw.empty:
        raise DataUnavailable(f"yfinance returned no data for {ticker}")
    df = _normalize(raw)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    df.to_csv(path)
    df.attrs["data_source"] = "yfinance"
    return df


def get_history(ticker: str, years: int = 6, source: str = "yfinance") -> pd.DataFrame:
    """Return daily OHLCV. ``source``: yfinance | synthetic | auto."""
    ticker = ticker.upper().strip()
    if source == "synthetic":
        return synthetic_ohlcv(ticker, bars=252 * years)
    try:
        return fetch_yfinance(ticker, years)
    except DataUnavailable:
        if source == "auto":
            log.warning("Falling back to SYNTHETIC data for %s", ticker)
            return synthetic_ohlcv(ticker, bars=252 * years)
        raise


def get_headlines(ticker: str, limit: int = 8) -> list[str]:
    """Recent news titles from yfinance. Returns [] on any failure (news is optional context)."""
    try:
        import yfinance as yf

        items = yf.Ticker(ticker).news or []
    except Exception:
        return []
    out: list[str] = []
    for item in items[:limit]:
        title = item.get("title") or (item.get("content") or {}).get("title")
        if title:
            out.append(str(title))
    return out
