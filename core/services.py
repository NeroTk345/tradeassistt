"""Orchestration layer shared by the Streamlit UI and the MCP server."""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timezone

import pandas as pd

from core import risk
from core.backtest import BacktestConfig, aggregate_metrics, run_backtest
from core.broker import LocalPaperBroker, make_broker
from core.config import PROJECT_ROOT, Settings, load_settings
from core.data import get_headlines, get_history
from core.screener import run_screener, screen_ticker

log = logging.getLogger(__name__)
BACKTEST_CACHE = PROJECT_ROOT / "data" / "backtest_latest.json"


def _jsonable(obj):
    if isinstance(obj, float) and not math.isfinite(obj):
        return None if math.isnan(obj) else ("inf" if obj > 0 else "-inf")
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    return obj


class Services:
    def __init__(self, settings: Settings | None = None, broker: LocalPaperBroker | None = None,
                 analyst=None, store=None):
        self.settings = settings or load_settings()
        self.broker = broker or make_broker(self.settings)
        self._analyst = analyst
        self._store = store
        self._frames: dict[tuple[str, int], pd.DataFrame] = {}

    # lazy so the MCP server never constructs an API client
    @property
    def store(self):
        if self._store is None:
            from ai.store import ResearchStore

            self._store = ResearchStore(self.settings.db_path)
        return self._store

    @property
    def analyst(self):
        if self._analyst is None:
            from ai.analyst import Analyst

            self._analyst = Analyst(self.settings.anthropic_api_key, self.settings.anthropic_model)
        return self._analyst

    # ------------------------------------------------------------------ data
    def load(self, ticker: str, years: int = 6) -> pd.DataFrame:
        key = (ticker.upper(), years)
        if key not in self._frames:
            self._frames[key] = get_history(ticker, years, self.settings.data_source)
        return self._frames[key]

    def last_prices(self, tickers: list[str]) -> dict[str, float]:
        out = {}
        for t in tickers:
            try:
                out[t] = float(self.load(t)["close"].iloc[-1])
            except Exception as exc:
                log.warning("no price for %s: %s", t, exc)
        return out

    def _held_prices(self) -> dict[str, float]:
        return self.last_prices([p.ticker for p in self.broker.get_positions()])

    # ------------------------------------------------------------------ read-only views
    def portfolio(self) -> dict:
        prices = self._held_prices()
        acct = self.broker.get_account(prices)
        positions = self.broker.get_positions(prices)
        return _jsonable({
            "mode": "PAPER",
            "account": acct.to_dict(),
            "positions": [p.to_dict() for p in positions],
            "stops_triggered": [p.ticker for p in self.broker.stops_triggered(prices)],
            "pending_tickets": [t.to_dict() for t in self.broker.list_tickets("PENDING")],
            "risk_limits": {
                "max_risk_per_trade": risk.MAX_RISK_PER_TRADE,
                "max_open_positions": risk.MAX_OPEN_POSITIONS,
                "daily_loss_limit": risk.DAILY_LOSS_LIMIT,
            },
            "new_tickets_allowed": risk.check_new_trade(
                acct.snapshot(frozenset(p.ticker for p in positions))).approved,
            "prices_are_last_close": True,
        })

    def screener(self, tickers: list[str] | None = None) -> list[dict]:
        tickers = [t.upper() for t in (tickers or self.settings.universe)]
        equity = self.broker.get_account(self._held_prices()).equity
        return [s.to_dict() for s in run_screener(tickers, self.load, equity)]

    def backtest(self, tickers: list[str] | None = None, years: int = 6, save: bool = True) -> dict:
        tickers = [t.upper() for t in (tickers or self.settings.universe)]
        cfg = BacktestConfig(initial_equity=self.settings.initial_equity,
                             slippage_pct=self.settings.slippage_pct,
                             commission_pct=self.settings.commission_pct)
        results, errors = [], {}
        for t in tickers:
            try:
                results.append(run_backtest(self.load(t, years), t, config=cfg))
            except Exception as exc:
                errors[t] = str(exc)
        summary = _jsonable({
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "years": years,
            "assumptions": {"signal_lag_bars": 1, "fill": "next open", "slippage_pct": cfg.slippage_pct,
                            "commission_pct": cfg.commission_pct, "risk_per_trade": cfg.risk_pct,
                            "note": "Each ticker is backtested independently on its own equity."},
            "data_sources": sorted({r.data_source for r in results}),
            "aggregate": aggregate_metrics(results),
            "per_ticker": [r.summary() for r in results],
            "errors": errors,
        })
        if save:
            BACKTEST_CACHE.parent.mkdir(parents=True, exist_ok=True)
            BACKTEST_CACHE.write_text(json.dumps(summary, indent=2))
        self._last_results = {r.ticker: r for r in results}
        return summary

    def backtest_summary(self, tickers: list[str] | None = None, years: int = 6) -> dict:
        """Cached summary if it matches the request, else a fresh run (not saved: read-only)."""
        if BACKTEST_CACHE.exists():
            cached = json.loads(BACKTEST_CACHE.read_text())
            want = sorted(t.upper() for t in (tickers or self.settings.universe))
            have = sorted(p["ticker"] for p in cached.get("per_ticker", []))
            if cached.get("years") == years and want == have:
                return cached | {"cached": True}
        return self.backtest(tickers, years, save=False) | {"cached": False}

    def analyze_ticker(self, ticker: str) -> dict:
        """Technical snapshot + latest stored AI note. Makes NO Claude API call."""
        ticker = ticker.upper().strip()
        df = self.load(ticker)
        setup = screen_ticker(df, ticker, self.broker.get_account(self._held_prices()).equity).to_dict()
        recent = df["close"].iloc[-21:]
        return _jsonable({
            "ticker": ticker,
            "setup": setup,
            "return_20d": float(recent.iloc[-1] / recent.iloc[0] - 1),
            "high_52w": float(df["high"].iloc[-252:].max()),
            "low_52w": float(df["low"].iloc[-252:].min()),
            "latest_ai_note": self.store.latest(ticker),
        })

    # ------------------------------------------------------------------ actions (UI only)
    def research(self, ticker: str, setup: dict) -> dict:
        headlines = get_headlines(ticker) if self.settings.data_source != "synthetic" else []
        note = self.analyst.analyze(ticker, setup, headlines)
        note["headlines_used"] = headlines
        self.store.save(note)
        return note

    def create_ticket_from_setup(self, setup: dict, note: dict | None = None):
        if not setup.get("signal"):
            raise ValueError(f"{setup.get('ticker')} has no active entry signal")
        prices = self._held_prices()
        rationale = (f"Pullback: RSI(2)={setup['rsi']} with close {setup['close']} > SMA200 "
                     f"{setup['sma_trend']}; stop = close - 2*ATR.")
        return self.broker.create_ticket(setup["ticker"], float(setup["close"]), float(setup["stop_price"]),
                                         rationale=rationale, ai_note=note, prices=prices)
