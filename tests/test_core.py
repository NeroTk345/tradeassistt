import math

import numpy as np
import pandas as pd
import pytest

from core import risk
from core.backtest import BacktestConfig, run_backtest
from core.data import synthetic_ohlcv
from core.indicators import atr, rsi, sma
from core.screener import run_screener
from core.strategy import StrategyParams, generate_signals


@pytest.fixture(scope="module")
def df():
    return synthetic_ohlcv("TEST", bars=1500)


# ---------------------------------------------------------------- look-ahead bias
def _perturb_future(df: pd.DataFrame, k: int, seed: int = 1) -> pd.DataFrame:
    """Replace every bar after position k with wildly different prices."""
    rng = np.random.default_rng(seed)
    out = df.copy()
    n = len(out) - k - 1
    scale = rng.uniform(0.3, 3.0, n)
    for col in ("open", "high", "low", "close"):
        out.iloc[k + 1:, out.columns.get_loc(col)] = out[col].iloc[k + 1:].to_numpy() * scale
    out["high"] = out[["open", "high", "low", "close"]].max(axis=1)
    out["low"] = out[["open", "high", "low", "close"]].min(axis=1)
    return out


@pytest.mark.parametrize("k", [400, 800, 1200])
def test_indicators_are_causal(df, k):
    alt = _perturb_future(df, k)
    for fn in (lambda d: sma(d["close"], 200), lambda d: rsi(d["close"], 2), lambda d: atr(d, 14)):
        pd.testing.assert_series_equal(fn(df).iloc[: k + 1], fn(alt).iloc[: k + 1])


@pytest.mark.parametrize("k", [400, 800, 1200])
def test_signals_do_not_use_future_data(df, k):
    a = generate_signals(df)
    b = generate_signals(_perturb_future(df, k))
    cols = ["entry_signal", "exit_signal", "stop_price"]
    pd.testing.assert_frame_equal(a[cols].iloc[: k + 1], b[cols].iloc[: k + 1])


@pytest.mark.parametrize("k", [400, 800, 1200])
def test_backtest_equity_unaffected_by_future(df, k):
    a = run_backtest(df, "T").equity
    b = run_backtest(_perturb_future(df, k), "T").equity
    pd.testing.assert_series_equal(a.iloc[: k + 1], b.iloc[: k + 1])


def test_entries_execute_one_bar_after_signal(df):
    res = run_backtest(df, "T")
    assert res.metrics["num_trades"] > 5, "fixture should generate trades"
    idx = res.signals.index
    for _, t in res.trades.iterrows():
        sig_pos, entry_pos = idx.get_loc(t["signal_date"]), idx.get_loc(t["entry_date"])
        assert entry_pos == sig_pos + 1
        assert bool(res.signals["entry_signal"].iloc[sig_pos]) is True
        # filled at next open plus slippage, never at the signal bar's close
        assert t["entry_price"] == pytest.approx(res.signals["open"].iloc[entry_pos] * 1.001)


def test_costs_reduce_returns(df):
    free = run_backtest(df, "T", config=BacktestConfig(slippage_pct=0, commission_pct=0))
    costly = run_backtest(df, "T", config=BacktestConfig(slippage_pct=0.001, commission_pct=0.0005))
    assert costly.equity.iloc[-1] < free.equity.iloc[-1]


def test_backtest_risk_per_trade_never_exceeds_1pct(df):
    res = run_backtest(df, "T")
    eq_before = res.equity.shift(1)
    for _, t in res.trades.iterrows():
        planned_risk = (t["entry_price"] - t["stop_price"]) * t["qty"]
        assert planned_risk <= 0.01 * eq_before.loc[t["entry_date"]] + 1e-6


def test_stop_loss_exit_is_gap_aware():
    idx = pd.bdate_range("2024-01-01", periods=260)
    close = np.linspace(100, 200, 260)
    d = pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
                      "volume": 5e6}, index=idx)
    # bar 250: sharp drop -> RSI(2) very low, still above SMA200 => signal
    d.iloc[250, d.columns.get_loc("close")] = d["close"].iloc[249] * 0.95
    d.iloc[250, d.columns.get_loc("low")] = d["close"].iloc[250] * 0.99
    # bar 251 (entry bar) stays weak so no exit signal fires before the gap
    for col, val in (("open", 186.0), ("high", 187.0), ("low", 185.0), ("close", 185.0)):
        d.iloc[251, d.columns.get_loc(col)] = val
    # bar 252 gaps far below any stop
    for col in ("open", "high", "low", "close"):
        d.iloc[252, d.columns.get_loc(col)] = 50.0
    res = run_backtest(d, "GAP")
    stops = res.trades[res.trades["exit_reason"] == "stop"]
    assert len(stops) == 1
    assert stops.iloc[0]["exit_price"] == pytest.approx(50.0 * 0.999)  # gap open, not stop price


# ---------------------------------------------------------------- position sizing
def test_position_size_basic():
    # equity 100k, risk 1% = 1000, stop distance 2 => 500 shares
    assert risk.position_size(100_000, 50.0, 48.0) == 500


def test_position_size_risk_is_clamped_to_hard_cap():
    assert risk.position_size(100_000, 50.0, 48.0, risk_pct=0.05) == 500


def test_position_size_respects_no_leverage_and_cash():
    # tight stop would want 100k shares; capped at equity / price
    assert risk.position_size(100_000, 100.0, 99.99) == 1000
    assert risk.position_size(100_000, 100.0, 99.99, cash=25_000) == 250


@pytest.mark.parametrize("entry,stop", [(50, 50), (50, 55), (0, -1), (math.nan, 1)])
def test_position_size_invalid_inputs(entry, stop):
    assert risk.position_size(100_000, entry, stop) == 0


def test_position_size_rounds_down():
    qty = risk.position_size(10_000, 33.33, 30.0)
    assert qty == 30 and qty * (33.33 - 30.0) <= 100


# ---------------------------------------------------------------- kill switch / limits
def _state(**kw):
    base = dict(equity=100_000, cash=100_000, start_of_day_equity=100_000, open_positions=0)
    base.update(kw)
    return risk.AccountSnapshot(**base)


def test_kill_switch_triggers_at_2pct():
    assert not risk.kill_switch_active(98_001, 100_000)
    assert risk.kill_switch_active(98_000, 100_000)
    d = risk.check_new_trade(_state(equity=97_500))
    assert not d.approved and any("kill-switch" in r for r in d.reasons)


def test_kill_switch_ignores_gains():
    assert risk.check_new_trade(_state(equity=110_000)).approved


def test_max_open_positions_includes_pending():
    assert not risk.check_new_trade(_state(open_positions=5)).approved
    assert not risk.check_new_trade(_state(open_positions=3, pending_tickets=2)).approved
    assert risk.check_new_trade(_state(open_positions=4)).approved


def test_check_rejects_oversized_trade_and_duplicates():
    s = _state(held_tickers=frozenset({"AAPL"}))
    assert not risk.check_new_trade(s, "AAPL", 100, 95, 10).approved
    assert not risk.check_new_trade(s, "MSFT", 100, 90, 200).approved  # risk 2000 > 1000
    assert risk.check_new_trade(s, "MSFT", 100, 90, 100).approved


def test_risk_limits_are_frozen():
    with pytest.raises(Exception):
        risk.LIMITS.max_risk_per_trade = 0.5  # type: ignore[misc]


# ---------------------------------------------------------------- screener
def test_screener_sorts_signals_first_and_handles_errors():
    def load(t):
        if t == "BAD":
            raise RuntimeError("no data")
        return synthetic_ohlcv(t, bars=600)

    setups = run_screener(["AAA", "BAD", "BBB", "CCC"], load, equity=100_000)
    assert setups[-1].ticker == "BAD" and setups[-1].error
    ok = [s for s in setups if not s.error]
    assert all(s.data_source == "synthetic" for s in ok)
    flags = [s.signal for s in ok]
    assert flags == sorted(flags, reverse=True)
    for s in ok:
        assert s.preview_risk <= 1000 + 1e-6
