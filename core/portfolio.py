"""Your real holdings: storage, valuation and a deterministic historical backtest.

The backtest answers "how would THIS mix of stocks have done over the last N years
versus a benchmark?". It is inherently hindsight-biased (you picked these stocks
today), which the UI states next to the result.
"""
from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

TRADING_DAYS = 252
_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-^=]{0,14}$")


@dataclass
class Holding:
    ticker: str
    shares: float
    cost_basis: float | None = None  # average purchase price per share, optional

    def to_dict(self) -> dict:
        return asdict(self)


def clean_ticker(raw: str) -> str:
    t = str(raw or "").strip().upper()
    if not _TICKER_RE.match(t):
        raise ValueError(f"ongeldige ticker: {raw!r}")
    return t


def normalize_holdings(rows: list[dict]) -> list[Holding]:
    """Validate editor rows; merge duplicate tickers (weighted cost basis). Raises ValueError with a readable message."""
    merged: dict[str, Holding] = {}
    for r in rows:
        tk = r.get("ticker")
        if tk is None or (isinstance(tk, float) and math.isnan(tk)) or str(tk).strip() == "":
            continue
        t = clean_ticker(tk)
        shares = r.get("shares")
        if shares is None or (isinstance(shares, float) and math.isnan(shares)) or float(shares) <= 0:
            raise ValueError(f"{t}: aantal moet groter dan 0 zijn")
        shares = float(shares)
        cb = r.get("cost_basis")
        cb = None if cb is None or (isinstance(cb, float) and math.isnan(cb)) or float(cb) <= 0 else float(cb)
        if t in merged:
            old = merged[t]
            total = old.shares + shares
            if old.cost_basis is not None and cb is not None:
                cb = (old.cost_basis * old.shares + cb * shares) / total
            else:
                cb = old.cost_basis or cb
            merged[t] = Holding(t, total, cb)
        else:
            merged[t] = Holding(t, shares, cb)
    return list(merged.values())


def serialize(holdings: list[Holding]) -> str:
    """Compact form for a URL query param: AAPL:10:150.5,MSFT:3"""
    parts = []
    for h in holdings:
        s = f"{h.ticker}:{h.shares:g}"
        if h.cost_basis is not None:
            s += f":{h.cost_basis:g}"
        parts.append(s)
    return ",".join(parts)


def deserialize(text: str) -> list[Holding]:
    rows = []
    for part in (text or "").split(","):
        bits = part.strip().split(":")
        if not bits or not bits[0]:
            continue
        try:
            rows.append({"ticker": bits[0], "shares": float(bits[1]) if len(bits) > 1 else None,
                         "cost_basis": float(bits[2]) if len(bits) > 2 else None})
        except ValueError:
            continue
    return normalize_holdings(rows)


class HoldingsStore:
    """SQLite table ``holdings`` in the app database."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._mem = sqlite3.connect(":memory:") if self.db_path == ":memory:" else None
        conn = self._c()
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS holdings (ticker TEXT PRIMARY KEY, shares REAL NOT NULL, "
                         "cost_basis REAL)")
        self._done(conn)

    def _c(self):
        return self._mem or sqlite3.connect(self.db_path)

    def _done(self, conn):
        if self._mem is None:
            conn.close()

    def load(self) -> list[Holding]:
        conn = self._c()
        rows = conn.execute("SELECT ticker, shares, cost_basis FROM holdings ORDER BY ticker").fetchall()
        self._done(conn)
        return [Holding(*r) for r in rows]

    def save(self, holdings: list[Holding]) -> None:
        conn = self._c()
        with conn:
            conn.execute("DELETE FROM holdings")
            conn.executemany("INSERT INTO holdings (ticker, shares, cost_basis) VALUES (?, ?, ?)",
                             [(h.ticker, h.shares, h.cost_basis) for h in holdings])
        self._done(conn)


# ---------------------------------------------------------------------- valuation
def valuation(holdings: list[Holding], prices: dict[str, float]) -> pd.DataFrame:
    rows = []
    for h in holdings:
        px = prices.get(h.ticker)
        value = h.shares * px if px is not None else np.nan
        cost = h.shares * h.cost_basis if h.cost_basis is not None else np.nan
        rows.append({"ticker": h.ticker, "shares": h.shares, "cost_basis": h.cost_basis, "last_price": px,
                     "value": value, "cost": cost,
                     "pnl": value - cost, "pnl_pct": (value / cost - 1) if cost and cost == cost else np.nan})
    df = pd.DataFrame(rows)
    if not df.empty:
        total = df["value"].sum(skipna=True)
        df["weight"] = df["value"] / total if total else np.nan
        df = df.sort_values("value", ascending=False, na_position="last").reset_index(drop=True)
    return df


# ---------------------------------------------------------------------- backtest
@dataclass
class PortfolioBacktest:
    value: pd.Series            # portfolio value over time
    benchmark: pd.Series | None  # benchmark scaled to the same starting value
    metrics: dict
    benchmark_metrics: dict | None
    per_holding: pd.DataFrame
    start: pd.Timestamp
    end: pd.Timestamp
    weights: dict[str, float]
    dropped: list[str]
    rebalance: str


def series_metrics(value: pd.Series, bench: pd.Series | None = None) -> dict:
    value = value.dropna()
    n = len(value)
    if n < 2:
        return {}
    rets = value.pct_change().dropna()
    years = (n - 1) / TRADING_DAYS
    total = value.iloc[-1] / value.iloc[0] - 1
    vol = float(rets.std() * np.sqrt(TRADING_DAYS))
    out = {
        "total_return": float(total),
        "cagr": float((1 + total) ** (1 / years) - 1) if years > 0 and total > -1 else -1.0,
        "volatility": vol,
        "sharpe": float(rets.mean() / rets.std() * np.sqrt(TRADING_DAYS)) if rets.std() > 0 else 0.0,
        "max_drawdown": float((value / value.cummax() - 1).min()),
        "best_day": float(rets.max()),
        "worst_day": float(rets.min()),
    }
    if bench is not None:
        b = bench.reindex(value.index).pct_change().dropna()
        r = rets.reindex(b.index)
        if len(b) > 2 and b.var() > 0:
            out["beta"] = float(np.cov(r, b)[0, 1] / b.var())
            out["correlation"] = float(np.corrcoef(r, b)[0, 1])
    return out


def run_portfolio_backtest(
    holdings: list[Holding],
    closes: dict[str, pd.Series],
    benchmark_close: pd.Series | None = None,
    years: int = 5,
    rebalance: str = "none",          # "none" (buy & hold) | "monthly"
    weights: dict[str, float] | None = None,
    cost_pct: float = 0.0015,         # slippage + commission per traded notional at rebalance
    initial_value: float | None = None,
) -> PortfolioBacktest:
    """Hold today's weights from ``years`` ago until now.

    Uses adjusted closes (dividends included when the data source adjusts). Tickers
    without data are dropped (and reported). The window starts at the latest first
    date among the remaining tickers, so every ticker is held for the whole period.
    """
    available = {h.ticker: closes[h.ticker].dropna() for h in holdings
                 if h.ticker in closes and closes[h.ticker] is not None and len(closes[h.ticker].dropna()) > 20}
    dropped = [h.ticker for h in holdings if h.ticker not in available]
    if not available:
        raise ValueError("geen koersdata voor je aandelen")
    px = pd.DataFrame(available).sort_index().ffill().dropna()
    cutoff = px.index[-1] - pd.DateOffset(years=years)
    px = px[px.index >= cutoff]
    if len(px) < 20:
        raise ValueError("te weinig gemeenschappelijke koershistorie")

    if weights is None:
        last = px.iloc[-1]
        vals = {h.ticker: h.shares * last[h.ticker] for h in holdings if h.ticker in px}
        tot = sum(vals.values())
        weights = {t: v / tot for t, v in vals.items()}
    else:
        tot = sum(w for t, w in weights.items() if t in px)
        weights = {t: w / tot for t, w in weights.items() if t in px}
    tickers = list(weights)
    w = np.array([weights[t] for t in tickers])
    prices = px[tickers].to_numpy()
    v0 = float(initial_value) if initial_value else 10_000.0

    units = w * v0 / prices[0]
    values = np.empty(len(px))
    month = px.index.to_period("M")
    for i in range(len(px)):
        if rebalance == "monthly" and i > 0 and month[i] != month[i - 1]:
            port_val = float(units @ prices[i])
            target = w * port_val / prices[i]
            turnover = float(np.abs(target - units) @ prices[i])
            port_val -= turnover * cost_pct
            units = w * port_val / prices[i]
        values[i] = units @ prices[i]
    value = pd.Series(values, index=px.index, name="portfolio")

    bench = None
    if benchmark_close is not None and len(benchmark_close.dropna()):
        b = benchmark_close.reindex(px.index).ffill().bfill()
        bench = (b / b.iloc[0] * v0).rename("benchmark")

    per = pd.DataFrame({
        "ticker": tickers,
        "weight": w,
        "total_return": prices[-1] / prices[0] - 1,
    })
    per["cagr"] = (1 + per["total_return"]) ** (TRADING_DAYS / max(len(px) - 1, 1)) - 1
    per["max_drawdown"] = [float((px[t] / px[t].cummax() - 1).min()) for t in tickers]
    # buy & hold: contributions sum exactly to the portfolio total return (approximate when rebalancing)
    per["contribution"] = w * (prices[-1] / prices[0] - 1)
    per = per.sort_values("weight", ascending=False).reset_index(drop=True)

    return PortfolioBacktest(
        value=value, benchmark=bench, metrics=series_metrics(value, bench),
        benchmark_metrics=series_metrics(bench) if bench is not None else None,
        per_holding=per, start=px.index[0], end=px.index[-1], weights=weights,
        dropped=dropped, rebalance=rebalance,
    )
