"""Broker abstraction.

- ``LocalPaperBroker``: fully working, persisted in SQLite.
- ``AlpacaPaperBroker`` / ``IBKRBroker``: adapter stubs with the same interface.

Position sizes are ALWAYS computed here via ``core.risk.position_size``; callers
(UI, AI) only supply ticker, entry and stop. Every ticket is re-checked against
the risk gate at approval time, and only ``approve_ticket`` creates a fill.
"""
from __future__ import annotations

import json
import sqlite3
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator

from core import risk
from core.config import Settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS account (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  cash REAL NOT NULL,
  initial_equity REAL NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS positions (
  ticker TEXT PRIMARY KEY,
  qty INTEGER NOT NULL,
  avg_price REAL NOT NULL,
  stop_price REAL,
  opened_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trade_tickets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticker TEXT NOT NULL,
  side TEXT NOT NULL CHECK (side IN ('BUY')),
  qty INTEGER NOT NULL,
  entry_price REAL NOT NULL,
  stop_price REAL NOT NULL,
  risk_amount REAL NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('PENDING','FILLED','REJECTED','CANCELLED')),
  rationale TEXT,
  ai_note_json TEXT,
  reject_reason TEXT,
  created_at TEXT NOT NULL,
  decided_at TEXT
);
CREATE TABLE IF NOT EXISTS fills (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticket_id INTEGER,
  ticker TEXT NOT NULL,
  side TEXT NOT NULL CHECK (side IN ('BUY','SELL')),
  qty INTEGER NOT NULL,
  price REAL NOT NULL,
  commission REAL NOT NULL,
  realized_pnl REAL,
  ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_equity (
  day TEXT PRIMARY KEY,
  start_equity REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS research_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticker TEXT NOT NULL,
  mode TEXT NOT NULL,
  note_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""


class BrokerError(RuntimeError):
    pass


class RiskRejected(BrokerError):
    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Position:
    ticker: str
    qty: int
    avg_price: float
    stop_price: float | None
    opened_at: str
    last_price: float | None = None

    @property
    def market_value(self) -> float:
        return self.qty * (self.last_price if self.last_price is not None else self.avg_price)

    @property
    def unrealized_pnl(self) -> float:
        return 0.0 if self.last_price is None else (self.last_price - self.avg_price) * self.qty

    def to_dict(self) -> dict:
        return asdict(self) | {"market_value": self.market_value, "unrealized_pnl": self.unrealized_pnl}


@dataclass
class TradeTicket:
    id: int
    ticker: str
    side: str
    qty: int
    entry_price: float
    stop_price: float
    risk_amount: float
    status: str
    rationale: str | None
    ai_note: dict | None
    reject_reason: str | None
    created_at: str
    decided_at: str | None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Fill:
    id: int
    ticket_id: int | None
    ticker: str
    side: str
    qty: int
    price: float
    commission: float
    realized_pnl: float | None
    ts: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class AccountState:
    cash: float
    equity: float
    initial_equity: float
    start_of_day_equity: float
    daily_drawdown: float
    kill_switch: bool
    open_positions: int
    pending_tickets: int
    paper: bool = True

    def snapshot(self, held: frozenset[str]) -> risk.AccountSnapshot:
        return risk.AccountSnapshot(
            equity=self.equity, cash=self.cash, start_of_day_equity=self.start_of_day_equity,
            open_positions=self.open_positions, pending_tickets=self.pending_tickets, held_tickers=held,
        )

    def to_dict(self) -> dict:
        return asdict(self)


class BaseBroker(ABC):
    paper: bool = True

    @abstractmethod
    def get_account(self, prices: dict[str, float] | None = None) -> AccountState: ...

    @abstractmethod
    def get_positions(self, prices: dict[str, float] | None = None) -> list[Position]: ...

    @abstractmethod
    def create_ticket(self, ticker: str, entry_price: float, stop_price: float,
                      rationale: str = "", ai_note: dict | None = None,
                      prices: dict[str, float] | None = None) -> TradeTicket: ...

    @abstractmethod
    def list_tickets(self, status: str | None = None) -> list[TradeTicket]: ...

    @abstractmethod
    def approve_ticket(self, ticket_id: int, fill_price: float,
                       prices: dict[str, float] | None = None) -> Fill: ...

    @abstractmethod
    def reject_ticket(self, ticket_id: int, reason: str = "rejected by user") -> None: ...

    @abstractmethod
    def close_position(self, ticker: str, price: float) -> Fill: ...


class LocalPaperBroker(BaseBroker):
    """SQLite-backed paper broker. Long-only, whole shares, slippage + commission on fills."""

    paper = True

    def __init__(self, db_path: str | Path, initial_equity: float = 100_000.0,
                 slippage_pct: float = risk.DEFAULT_SLIPPAGE_PCT,
                 commission_pct: float = risk.DEFAULT_COMMISSION_PCT,
                 today: callable = date.today):
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.slippage_pct = slippage_pct
        self.commission_pct = commission_pct
        self._today = today
        self._mem_conn = sqlite3.connect(":memory:") if self.db_path == ":memory:" else None
        with self._conn() as c:
            c.executescript(SCHEMA)
            if c.execute("SELECT 1 FROM account WHERE id = 1").fetchone() is None:
                c.execute("INSERT INTO account (id, cash, initial_equity, created_at) VALUES (1, ?, ?, ?)",
                          (initial_equity, initial_equity, _now()))

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = self._mem_conn or sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            if self._mem_conn is None:
                conn.close()

    # ------------------------------------------------------------------ reads
    def get_positions(self, prices: dict[str, float] | None = None) -> list[Position]:
        prices = prices or {}
        with self._conn() as c:
            rows = c.execute("SELECT * FROM positions ORDER BY ticker").fetchall()
        return [Position(r["ticker"], r["qty"], r["avg_price"], r["stop_price"], r["opened_at"],
                         prices.get(r["ticker"])) for r in rows]

    def get_account(self, prices: dict[str, float] | None = None) -> AccountState:
        positions = self.get_positions(prices)
        with self._conn() as c:
            acct = c.execute("SELECT cash, initial_equity FROM account WHERE id = 1").fetchone()
            pending = c.execute("SELECT COUNT(*) FROM trade_tickets WHERE status='PENDING'").fetchone()[0]
            equity = acct["cash"] + sum(p.market_value for p in positions)
            day = self._today().isoformat()
            row = c.execute("SELECT start_equity FROM daily_equity WHERE day = ?", (day,)).fetchone()
            if row is None:
                c.execute("INSERT INTO daily_equity (day, start_equity) VALUES (?, ?)", (day, equity))
                sod = equity
            else:
                sod = row["start_equity"]
        return AccountState(
            cash=acct["cash"], equity=equity, initial_equity=acct["initial_equity"],
            start_of_day_equity=sod, daily_drawdown=risk.daily_drawdown(equity, sod),
            kill_switch=risk.kill_switch_active(equity, sod), open_positions=len(positions),
            pending_tickets=pending, paper=True,
        )

    def list_tickets(self, status: str | None = None) -> list[TradeTicket]:
        q, args = "SELECT * FROM trade_tickets", ()
        if status:
            q, args = q + " WHERE status = ?", (status.upper(),)
        with self._conn() as c:
            rows = c.execute(q + " ORDER BY id DESC", args).fetchall()
        return [self._ticket(r) for r in rows]

    def get_ticket(self, ticket_id: int) -> TradeTicket:
        with self._conn() as c:
            r = c.execute("SELECT * FROM trade_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if r is None:
            raise BrokerError(f"ticket {ticket_id} not found")
        return self._ticket(r)

    def list_fills(self, limit: int = 100) -> list[Fill]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM fills ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [Fill(**dict(r)) for r in rows]

    @staticmethod
    def _ticket(r: sqlite3.Row) -> TradeTicket:
        d = dict(r)
        raw_note = d.pop("ai_note_json", None)
        d["ai_note"] = json.loads(raw_note) if raw_note else None
        return TradeTicket(**d)

    def _held(self) -> frozenset[str]:
        return frozenset(p.ticker for p in self.get_positions())

    # ------------------------------------------------------------------ writes
    def create_ticket(self, ticker: str, entry_price: float, stop_price: float,
                      rationale: str = "", ai_note: dict | None = None,
                      prices: dict[str, float] | None = None) -> TradeTicket:
        ticker = ticker.upper().strip()
        acct = self.get_account(prices)
        with self._conn() as c:
            pending_same = c.execute("SELECT 1 FROM trade_tickets WHERE status='PENDING' AND ticker=?",
                                     (ticker,)).fetchone()
        if pending_same:
            raise RiskRejected([f"A pending ticket for {ticker} already exists"])
        qty = risk.position_size(acct.equity, entry_price, stop_price, risk.MAX_RISK_PER_TRADE, cash=acct.cash)
        decision = risk.check_new_trade(acct.snapshot(self._held()), ticker, entry_price, stop_price, qty)
        if not decision.approved:
            raise RiskRejected(decision.reasons)
        with self._conn() as c:
            cur = c.execute(
                """INSERT INTO trade_tickets (ticker, side, qty, entry_price, stop_price, risk_amount,
                   status, rationale, ai_note_json, created_at) VALUES (?, 'BUY', ?, ?, ?, ?, 'PENDING', ?, ?, ?)""",
                (ticker, qty, entry_price, stop_price, round((entry_price - stop_price) * qty, 2),
                 rationale, json.dumps(ai_note) if ai_note else None, _now()),
            )
            tid = cur.lastrowid
        return self.get_ticket(tid)

    def approve_ticket(self, ticket_id: int, fill_price: float,
                       prices: dict[str, float] | None = None) -> Fill:
        """Human-only action. Re-runs the risk gate with the ACTUAL fill price before filling."""
        t = self.get_ticket(ticket_id)
        if t.status != "PENDING":
            raise BrokerError(f"ticket {ticket_id} is {t.status}, not PENDING")
        px = fill_price * (1 + self.slippage_pct)
        acct = self.get_account(prices)
        # this ticket is one of the pending ones; don't count it against itself
        snap = acct.snapshot(self._held())
        snap = replace(snap, pending_tickets=max(snap.pending_tickets - 1, 0))
        cash_for_shares = acct.cash / (1 + self.commission_pct)
        qty = min(t.qty, risk.position_size(acct.equity, px, t.stop_price, cash=cash_for_shares))
        decision = risk.check_new_trade(snap, t.ticker, px, t.stop_price, qty)
        if not decision.approved:
            self.reject_ticket(ticket_id, "risk re-check failed: " + "; ".join(decision.reasons))
            raise RiskRejected(decision.reasons)
        commission = px * qty * self.commission_pct
        with self._conn() as c:
            c.execute("UPDATE account SET cash = cash - ? WHERE id = 1", (px * qty + commission,))
            c.execute("INSERT INTO positions (ticker, qty, avg_price, stop_price, opened_at) VALUES (?, ?, ?, ?, ?)",
                      (t.ticker, qty, px, t.stop_price, _now()))
            c.execute("UPDATE trade_tickets SET status='FILLED', qty=?, decided_at=? WHERE id=?",
                      (qty, _now(), ticket_id))
            cur = c.execute(
                "INSERT INTO fills (ticket_id, ticker, side, qty, price, commission, realized_pnl, ts) "
                "VALUES (?, ?, 'BUY', ?, ?, ?, NULL, ?)",
                (ticket_id, t.ticker, qty, px, commission, _now()))
            fid = cur.lastrowid
        return Fill(fid, ticket_id, t.ticker, "BUY", qty, px, commission, None, _now())

    def reject_ticket(self, ticket_id: int, reason: str = "rejected by user") -> None:
        with self._conn() as c:
            n = c.execute("UPDATE trade_tickets SET status='REJECTED', reject_reason=?, decided_at=? "
                          "WHERE id=? AND status='PENDING'", (reason, _now(), ticket_id)).rowcount
        if n == 0:
            raise BrokerError(f"ticket {ticket_id} is not pending")

    def close_position(self, ticker: str, price: float) -> Fill:
        ticker = ticker.upper()
        with self._conn() as c:
            pos = c.execute("SELECT * FROM positions WHERE ticker = ?", (ticker,)).fetchone()
            if pos is None:
                raise BrokerError(f"no open position in {ticker}")
            px = price * (1 - self.slippage_pct)
            commission = px * pos["qty"] * self.commission_pct
            entry_comm = pos["avg_price"] * pos["qty"] * self.commission_pct
            pnl = (px - pos["avg_price"]) * pos["qty"] - commission - entry_comm
            c.execute("UPDATE account SET cash = cash + ? WHERE id = 1", (px * pos["qty"] - commission,))
            c.execute("DELETE FROM positions WHERE ticker = ?", (ticker,))
            ts = _now()
            cur = c.execute(
                "INSERT INTO fills (ticket_id, ticker, side, qty, price, commission, realized_pnl, ts) "
                "VALUES (NULL, ?, 'SELL', ?, ?, ?, ?, ?)", (ticker, pos["qty"], px, commission, pnl, ts))
            fid = cur.lastrowid
        return Fill(fid, None, ticker, "SELL", pos["qty"], px, commission, pnl, ts)

    def stops_triggered(self, prices: dict[str, float]) -> list[Position]:
        """Positions whose last price is at/below their stop. The UI surfaces these; it does not auto-sell."""
        return [p for p in self.get_positions(prices)
                if p.stop_price is not None and p.last_price is not None and p.last_price <= p.stop_price]


# ---------------------------------------------------------------------- adapters (stubs)
class _ExternalBrokerStub(BaseBroker):
    """Shared behaviour for real-broker adapters: refuse to run unless explicitly in paper mode."""

    name = "external"

    def __init__(self, settings: Settings):
        if not settings.paper_trading:
            raise BrokerError(f"{self.name}: live trading is disabled in this application.")
        self.settings = settings

    def _todo(self, *_a, **_kw):
        raise NotImplementedError(f"{self.name} adapter is a stub. Use LocalPaperBroker.")

    get_account = get_positions = create_ticket = list_tickets = _todo  # type: ignore[assignment]
    approve_ticket = reject_ticket = close_position = _todo  # type: ignore[assignment]


class AlpacaPaperBroker(_ExternalBrokerStub):
    """Adapter target: ``alpaca-py`` TradingClient(api_key, secret, paper=True).

    Implementation notes:
      - get_account -> TradingClient.get_account(); equity / last_equity for start-of-day.
      - approve_ticket -> MarketOrderRequest + stop via OrderClass.OTO / StopLossRequest.
      - Keep tickets in the local SQLite queue; only the fill step talks to Alpaca.
    """

    name = "alpaca"


class IBKRBroker(_ExternalBrokerStub):
    """Adapter target: ``ib_insync`` IB().connect('127.0.0.1', 7497, clientId=...) (7497 = TWS paper port).

    Implementation notes:
      - get_positions -> ib.positions(); get_account -> ib.accountSummary() NetLiquidation.
      - approve_ticket -> ib.bracketOrder(...) placed only after the local risk re-check.
    """

    name = "ibkr"


def make_broker(settings: Settings, kind: str = "local") -> BaseBroker:
    if not settings.paper_trading:
        raise BrokerError("PAPER_TRADING=false is not supported. Set PAPER_TRADING=true in .env.")
    if kind == "local":
        return LocalPaperBroker(settings.db_path, settings.initial_equity,
                                settings.slippage_pct, settings.commission_pct)
    if kind == "alpaca":
        return AlpacaPaperBroker(settings)
    if kind == "ibkr":
        return IBKRBroker(settings)
    raise ValueError(f"unknown broker kind {kind!r}")
