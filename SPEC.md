# TradeAssist: Specification

Local stock research and **paper-trading** assistant. Deterministic Python engine,
Claude for qualitative research only, MCP server for read-only access from Claude Desktop,
Streamlit dashboard with a manual approval queue.

## 1. Design principles

| Rule | Where enforced |
|---|---|
| All numbers (prices, indicators, sizing, P&L, orders) are computed by deterministic Python | `core/` |
| The LLM never sizes positions, never creates or approves orders | `ai/` has no import of `core.broker`; AI output schema has no quantity fields |
| Paper trading only by default | `core/config.py` + `core/broker.make_broker()` |
| Every order goes through a human click | `app.py` "Approve Paper Trade" -> `LocalPaperBroker.approve_ticket()` |
| Risk limits are constants, not settings | `core/risk.py` (`RiskLimits` is frozen; requested risk is clamped to 1%) |
| Backtests have no look-ahead | `core/backtest.py` shifts all signals by 1 bar; fills at next open |

## 2. Folder structure

```
tradeassist/
├── SPEC.md, README.md, requirements.txt, .env.example
├── app.py                      # Streamlit entry: navigation + holdings restore from link
├── ui/                         # Pages: home, my_portfolio, screener, strategy, paper, research, info
├── core/
│   ├── config.py               # .env loading, Settings (PAPER_TRADING enforced)
│   ├── data.py                 # OHLCV fetch (yfinance) + disk cache + synthetic fallback
│   ├── indicators.py           # SMA, RSI (Wilder), ATR - causal only
│   ├── strategy.py             # Mean-reversion pullback strategy (raw signals)
│   ├── backtest.py             # Bar-by-bar backtester (shift(1), slippage, commission)
│   ├── risk.py                 # Hard-coded guardrails, position sizing, kill-switch
│   ├── screener.py             # Runs strategy on a universe, returns setups
│   ├── broker.py               # BaseBroker, LocalPaperBroker (SQLite), Alpaca/IBKR stubs
│   ├── portfolio.py            # User holdings: storage, valuation, buy&hold / rebalanced backtest
│   └── services.py             # Orchestration shared by UI and MCP server
├── ai/
│   ├── analyst.py              # Risk notes: Gemini (free) / Claude providers + mock mode
│   └── store.py                # SQLite persistence of research notes
├── mcp_server/
│   └── server.py               # Read-only MCP tools (stdio)
├── tests/
│   ├── test_core.py
│   ├── test_broker_ai.py
│   └── test_smoke.py
└── data/                       # SQLite DB + price cache (gitignored)
```

## 3. Strategy: mean-reversion pullback (long only)

Computed on daily bars, all indicators causal (value at bar *t* uses bars <= *t*):

- **Trend filter:** `close > SMA(200)`
- **Pullback:** `RSI(2) < 10`
- **Entry signal** at bar *t* when both hold. **Execution** at the open of bar *t+1*.
- **Initial stop:** `close_t - 2.0 * ATR(14)_t`
- **Exit signal:** `close > SMA(5)` or held >= 10 bars. Executed at next open.
- **Stop hit:** if `low <= stop` during a bar, exit at `min(open, stop)` (gap-aware).

## 4. Backtest contract

`run_backtest(df, params, initial_equity) -> BacktestResult`

- `entry_signal`/`exit_signal` from strategy are shifted 1 bar before use.
- Fill price buy: `open * (1 + slippage)`, sell: `price * (1 - slippage)`; default slippage 0.10%.
- Commission: 0.05% of notional per side (configurable, min 0).
- Sizing via `risk.position_size()` (1% of equity at risk vs. stop distance, no leverage).
- Output: `trades` DataFrame, `equity` Series, `metrics` dict:
  `total_return, cagr, max_drawdown, sharpe, win_rate, num_trades, profit_factor, avg_trade_return, exposure`.

## 5. Risk guardrails (`core/risk.py`)

| Constant | Value |
|---|---|
| `MAX_RISK_PER_TRADE` | 0.01 (1.0% of equity) |
| `MAX_OPEN_POSITIONS` | 5 |
| `DAILY_LOSS_LIMIT` | 0.02 (2.0% drawdown from start-of-day equity) |
| `MAX_POSITION_NOTIONAL_PCT` | 1.0 (no leverage) |

`check_new_trade(state) -> RiskDecision(approved: bool, reasons: list[str])` is called
both when a ticket is created **and** again when it is approved.

## 6. SQLite schema (`data/tradeassist.db`)

```sql
CREATE TABLE account (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  cash REAL NOT NULL,
  initial_equity REAL NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE positions (
  ticker TEXT PRIMARY KEY,
  qty INTEGER NOT NULL,
  avg_price REAL NOT NULL,
  stop_price REAL,
  opened_at TEXT NOT NULL
);
CREATE TABLE trade_tickets (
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
CREATE TABLE fills (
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
CREATE TABLE daily_equity (
  day TEXT PRIMARY KEY,          -- YYYY-MM-DD
  start_equity REAL NOT NULL
);
CREATE TABLE holdings (
  ticker TEXT PRIMARY KEY,
  shares REAL NOT NULL,
  cost_basis REAL                -- optional average purchase price
);
CREATE TABLE research_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticker TEXT NOT NULL,
  mode TEXT NOT NULL,            -- 'gemini' | 'claude' | 'mock'
  note_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
```

## 7. API contracts

### core.broker.BaseBroker
```
get_account(prices: dict[str,float] | None) -> AccountState
get_positions() -> list[Position]
create_ticket(ticker, entry_price, stop_price, rationale, ai_note) -> TradeTicket   # sizing done internally
list_tickets(status=None) -> list[TradeTicket]
approve_ticket(ticket_id, fill_price, prices) -> Fill        # human-only path
reject_ticket(ticket_id, reason) -> None
close_position(ticker, price) -> Fill
```

### ai.analyst.Analyst
```
analyze(ticker: str, setup: dict, headlines: list[str]) -> dict   # RiskNote, see schema
```
RiskNote JSON schema (strict, no quantity/size fields):
```
{ ticker, mode, setup_summary, bull_case[], bear_case[], key_risks[],
  event_risk_flags[], risk_rating: low|medium|high,
  recommendation: proceed_to_review|caution|avoid, confidence: low|medium|high }
```

### MCP tools (read-only)
| Tool | Args | Returns |
|---|---|---|
| `get_portfolio` | - | cash, equity, positions, pending tickets, risk status |
| `run_screener` | `tickers?: list[str]` | setups with signal, indicators, stop, preview size |
| `get_backtest_summary` | `tickers?: list[str]`, `years?: int` | per-ticker + aggregate metrics |
| `analyze_ticker` | `ticker: str` | technical snapshot + latest stored AI note (no new API call) |
| `get_my_holdings` | `years?: int`, `rebalance?: none\|monthly` | holdings valuation + backtest vs benchmark |

## 8. Data sources

`DATA_SOURCE` env: `yfinance` (default), `synthetic`, or `auto` (yfinance, fall back to
synthetic). Every result carries `data_source` so synthetic data is never mistaken for real data.
