"""Hard-coded risk guardrails. These are constants on purpose: not read from .env, not overridable by the UI or AI."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

MAX_RISK_PER_TRADE = 0.01        # 1.0% of equity at risk per trade (entry - stop) * qty
MAX_OPEN_POSITIONS = 5
DAILY_LOSS_LIMIT = 0.02          # halt new tickets after 2.0% drawdown from start-of-day equity
MAX_POSITION_NOTIONAL_PCT = 1.0  # no leverage: a single position can never exceed equity
DEFAULT_SLIPPAGE_PCT = 0.001     # 0.10%
DEFAULT_COMMISSION_PCT = 0.0005  # 0.05% per side


@dataclass(frozen=True)
class RiskLimits:
    max_risk_per_trade: float = MAX_RISK_PER_TRADE
    max_open_positions: int = MAX_OPEN_POSITIONS
    daily_loss_limit: float = DAILY_LOSS_LIMIT
    max_position_notional_pct: float = MAX_POSITION_NOTIONAL_PCT


LIMITS = RiskLimits()


@dataclass(frozen=True)
class AccountSnapshot:
    equity: float
    cash: float
    start_of_day_equity: float
    open_positions: int
    pending_tickets: int = 0
    held_tickers: frozenset[str] = frozenset()


@dataclass
class RiskDecision:
    approved: bool
    reasons: list[str] = field(default_factory=list)


def position_size(
    equity: float,
    entry: float,
    stop: float,
    risk_pct: float = MAX_RISK_PER_TRADE,
    cash: float | None = None,
    limits: RiskLimits = LIMITS,
) -> int:
    """Whole shares such that (entry - stop) * qty <= risk_pct * equity, with risk_pct clamped to the hard cap.

    Also capped so notional never exceeds equity (no leverage) or available cash. Returns 0 if invalid.
    """
    if not all(map(math.isfinite, (equity, entry, stop))) or equity <= 0 or entry <= 0:
        return 0
    per_share_risk = entry - stop
    if per_share_risk <= 0:
        return 0
    risk_pct = max(0.0, min(risk_pct, limits.max_risk_per_trade))
    qty = math.floor((equity * risk_pct) / per_share_risk)
    max_by_notional = math.floor(equity * limits.max_position_notional_pct / entry)
    qty = min(qty, max_by_notional)
    if cash is not None:
        qty = min(qty, math.floor(max(cash, 0.0) / entry))
    return max(int(qty), 0)


def daily_drawdown(equity: float, start_of_day_equity: float) -> float:
    if start_of_day_equity <= 0:
        return 0.0
    return max(0.0, (start_of_day_equity - equity) / start_of_day_equity)


def kill_switch_active(equity: float, start_of_day_equity: float, limits: RiskLimits = LIMITS) -> bool:
    return daily_drawdown(equity, start_of_day_equity) >= limits.daily_loss_limit


def check_new_trade(
    state: AccountSnapshot,
    ticker: str | None = None,
    entry: float | None = None,
    stop: float | None = None,
    qty: int | None = None,
    count_pending: bool = True,
    limits: RiskLimits = LIMITS,
) -> RiskDecision:
    """Gate for creating AND approving tickets. Any reason => rejected."""
    reasons: list[str] = []
    if kill_switch_active(state.equity, state.start_of_day_equity, limits):
        dd = daily_drawdown(state.equity, state.start_of_day_equity)
        reasons.append(f"Daily loss kill-switch active: drawdown {dd:.2%} >= {limits.daily_loss_limit:.2%}")
    slots_used = state.open_positions + (state.pending_tickets if count_pending else 0)
    if slots_used >= limits.max_open_positions:
        reasons.append(f"Max open positions reached ({slots_used}/{limits.max_open_positions}, incl. pending)")
    if ticker and ticker.upper() in state.held_tickers:
        reasons.append(f"Already holding {ticker.upper()}")
    if entry is not None and stop is not None:
        if stop >= entry:
            reasons.append("Stop must be below entry for a long trade")
        elif qty is not None:
            risk = (entry - stop) * qty
            if risk > limits.max_risk_per_trade * state.equity + 1e-6:
                reasons.append(f"Trade risk {risk:.2f} exceeds {limits.max_risk_per_trade:.1%} of equity")
            if qty <= 0:
                reasons.append("Position size is zero (stop too wide or not enough cash)")
            if entry * qty > state.cash + 1e-6:
                reasons.append("Insufficient cash")
    return RiskDecision(approved=not reasons, reasons=reasons)
