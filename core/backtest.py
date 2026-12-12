"""Bar-by-bar backtester.

Look-ahead protection: every signal produced at bar t is shifted by one bar
(``shift(1)``) and executed at the OPEN of bar t+1. Stops are checked against
bar t+1's low (gap-aware). Slippage and commission are applied on every fill.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from core.risk import DEFAULT_COMMISSION_PCT, DEFAULT_SLIPPAGE_PCT, MAX_RISK_PER_TRADE, position_size
from core.strategy import StrategyParams, generate_signals

TRADING_DAYS = 252


@dataclass
class BacktestConfig:
    initial_equity: float = 100_000.0
    slippage_pct: float = DEFAULT_SLIPPAGE_PCT
    commission_pct: float = DEFAULT_COMMISSION_PCT
    risk_pct: float = MAX_RISK_PER_TRADE


@dataclass
class BacktestResult:
    ticker: str
    trades: pd.DataFrame
    equity: pd.Series
    metrics: dict
    signals: pd.DataFrame = field(repr=False)
    data_source: str = "unknown"

    def summary(self) -> dict:
        return {"ticker": self.ticker, "data_source": self.data_source, **self.metrics}


def compute_metrics(equity: pd.Series, trades: pd.DataFrame, exposure_bars: int) -> dict:
    n = len(equity)
    if n < 2:
        return {k: 0.0 for k in ("total_return", "cagr", "max_drawdown", "sharpe", "win_rate",
                                 "profit_factor", "avg_trade_return", "exposure")} | {"num_trades": 0}
    total_return = equity.iloc[-1] / equity.iloc[0] - 1
    years = n / TRADING_DAYS
    cagr = (equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1 if equity.iloc[-1] > 0 else -1.0
    rets = equity.pct_change().dropna()
    sharpe = float(rets.mean() / rets.std() * np.sqrt(TRADING_DAYS)) if rets.std() > 0 else 0.0
    dd = equity / equity.cummax() - 1
    num_trades = len(trades)
    if num_trades:
        wins = trades.loc[trades["pnl"] > 0, "pnl"].sum()
        losses = -trades.loc[trades["pnl"] < 0, "pnl"].sum()
        win_rate = float((trades["pnl"] > 0).mean())
        profit_factor = float(wins / losses) if losses > 0 else float("inf") if wins > 0 else 0.0
        avg_trade = float(trades["return_pct"].mean())
    else:
        win_rate = profit_factor = avg_trade = 0.0
    return {
        "total_return": float(total_return),
        "cagr": float(cagr),
        "max_drawdown": float(dd.min()),
        "sharpe": sharpe,
        "win_rate": win_rate,
        "num_trades": int(num_trades),
        "profit_factor": profit_factor,
        "avg_trade_return": avg_trade,
        "exposure": exposure_bars / n,
    }


def run_backtest(
    df: pd.DataFrame,
    ticker: str = "TICKER",
    params: StrategyParams | None = None,
    config: BacktestConfig | None = None,
) -> BacktestResult:
    params = params or StrategyParams()
    cfg = config or BacktestConfig()
    sig = generate_signals(df, params)

    # --- the one place look-ahead is prevented: act on YESTERDAY's signal ---
    entry_exec = sig["entry_signal"].shift(1, fill_value=False).astype(bool).to_numpy()
    exit_exec = sig["exit_signal"].shift(1, fill_value=False).astype(bool).to_numpy()
    stop_exec = sig["stop_price"].shift(1).to_numpy()

    o, h, l, c = (sig[col].to_numpy() for col in ("open", "high", "low", "close"))
    dates = sig.index
    slip, comm = cfg.slippage_pct, cfg.commission_pct

    cash = cfg.initial_equity
    qty = 0
    entry_px = stop = entry_comm = 0.0
    entry_i = -1
    bars_held = 0
    exposure = 0
    trades: list[dict] = []
    equity = np.empty(len(sig))

    def close_trade(i: int, raw_px: float, reason: str) -> None:
        nonlocal cash, qty, bars_held
        px = raw_px * (1 - slip)
        notional = px * qty
        exit_comm = notional * comm
        cash += notional - exit_comm
        pnl = (px - entry_px) * qty - entry_comm - exit_comm
        trades.append({
            "ticker": ticker,
            "signal_date": dates[entry_i - 1],
            "entry_date": dates[entry_i],
            "exit_date": dates[i],
            "entry_price": entry_px,
            "exit_price": px,
            "stop_price": stop,
            "qty": qty,
            "pnl": pnl,
            "return_pct": pnl / (entry_px * qty),
            "bars_held": bars_held,
            "exit_reason": reason,
        })
        qty = 0
        bars_held = 0

    for i in range(len(sig)):
        if qty > 0:
            if exit_exec[i] or bars_held >= params.max_hold_bars:
                close_trade(i, o[i], "signal" if exit_exec[i] else "time")
            elif l[i] <= stop:
                close_trade(i, min(o[i], stop), "stop")

        if qty == 0 and entry_exec[i] and i > 0 and np.isfinite(stop_exec[i]) and o[i] > stop_exec[i]:
            fill = o[i] * (1 + slip)
            new_stop = float(stop_exec[i])
            # cash net of the commission we are about to pay
            n_shares = position_size(cash, fill, new_stop, cfg.risk_pct, cash=cash / (1 + comm))
            if n_shares > 0:
                qty, entry_px, stop, entry_i = n_shares, fill, new_stop, i
                entry_comm = fill * qty * comm
                cash -= fill * qty + entry_comm
                bars_held = 0
                if l[i] <= stop:  # stopped out on the entry bar (conservative)
                    close_trade(i, stop, "stop")

        if qty > 0:
            bars_held += 1
            exposure += 1
        equity[i] = cash + qty * c[i]

    if qty > 0:  # mark open trade closed at last close for reporting
        close_trade(len(sig) - 1, c[-1], "end_of_data")
        equity[-1] = cash

    eq = pd.Series(equity, index=dates, name="equity")
    trades_df = pd.DataFrame(trades)
    return BacktestResult(
        ticker=ticker,
        trades=trades_df,
        equity=eq,
        metrics=compute_metrics(eq, trades_df, exposure),
        signals=sig,
        data_source=df.attrs.get("data_source", "unknown"),
    )


def aggregate_metrics(results: list[BacktestResult]) -> dict:
    """Equal-weight average of per-ticker metrics plus pooled trade stats."""
    if not results:
        return {}
    keys = ["total_return", "cagr", "max_drawdown", "sharpe", "exposure"]
    agg = {f"avg_{k}": float(np.mean([r.metrics[k] for r in results])) for k in keys}
    all_trades = pd.concat([r.trades for r in results if not r.trades.empty], ignore_index=True) \
        if any(not r.trades.empty for r in results) else pd.DataFrame()
    agg["total_trades"] = int(len(all_trades))
    agg["pooled_win_rate"] = float((all_trades["pnl"] > 0).mean()) if len(all_trades) else 0.0
    agg["pooled_avg_trade_return"] = float(all_trades["return_pct"].mean()) if len(all_trades) else 0.0
    agg["worst_max_drawdown"] = float(min(r.metrics["max_drawdown"] for r in results))
    return agg
