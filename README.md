# TradeAssist

Local stock research and **paper-trading** assistant.

- **Deterministic engine (`core/`)**: data, indicators, a mean-reversion pullback strategy, a
  look-ahead-free backtester, hard-coded risk limits and a SQLite paper broker.
- **Claude (`ai/`)**: qualitative risk notes only, as strict structured JSON. Claude never sizes
  positions, never creates or approves orders.
- **MCP server (`mcp_server/`)**: four read-only tools so you can query the app from Claude Desktop.
- **Streamlit UI (`app.py`)**: screener, backtest, AI research and a pending-ticket queue with a manual
  **Approve Paper Trade** button. Nothing fills without that click.

See [SPEC.md](SPEC.md) for the architecture, SQLite schema and API contracts.

## Setup

Requires Python 3.11+.

```bash
cd tradeassist
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env`:

| Variable | Meaning |
|---|---|
| `ANTHROPIC_API_KEY` | Optional. Empty = analyst runs in rule-based **mock** mode. Get a key at console.anthropic.com. |
| `PAPER_TRADING` | Must be `true`. The app refuses to start a broker otherwise. |
| `ANTHROPIC_MODEL` | Default `claude-opus-5-5`. |
| `DATA_SOURCE` | `yfinance` (real data, default), `synthetic` (offline, deterministic fake data), `auto` (yfinance, fall back to synthetic). |
| `INITIAL_EQUITY`, `DB_PATH` | Paper account size and SQLite location. |
| `SLIPPAGE_PCT`, `COMMISSION_PCT` | Cost assumptions for backtests and paper fills (0.001 / 0.0005). |

## Run

```bash
streamlit run app.py          # dashboard on http://localhost:8501
pytest                        # 51 tests: look-ahead, sizing, kill-switch, broker, AI, smoke
python -m mcp_server.server   # MCP server on stdio (normally launched by Claude Desktop)
```

Typical flow: **Screener -> AI research -> Create ticket -> Pending Trade Tickets -> Approve Paper Trade.**
Tickets are sized by the risk engine at creation and re-checked at approval with the actual fill price
(last close + slippage). A breached stop is flagged in the UI; it is not sold automatically.

## Claude Desktop (MCP)

Add this to `claude_desktop_config.json`
(macOS: `~/Library/Application Support/Claude/`, Windows: `%APPDATA%\Claude\`).
Use absolute paths, and the Python from your venv:

```json
{
  "mcpServers": {
    "tradeassist": {
      "command": "/ABSOLUTE/PATH/tradeassist/.venv/bin/python",
      "args": ["-m", "mcp_server.server"],
      "cwd": "/ABSOLUTE/PATH/tradeassist",
      "env": { "PYTHONPATH": "/ABSOLUTE/PATH/tradeassist" }
    }
  }
}
```

Restart Claude Desktop. Tools:

| Tool | What it returns |
|---|---|
| `get_portfolio` | Cash, equity, positions, pending tickets, daily drawdown, kill-switch |
| `run_screener(tickers?)` | Setups with signal, RSI, SMA200, ATR stop, preview size |
| `get_backtest_summary(tickers?, years?)` | Per-ticker and aggregate metrics (cached from the UI when it matches) |
| `analyze_ticker(ticker)` | Technical snapshot + latest stored AI note. Makes no Claude API call. |

None of the tools can create, approve or cancel trades.

## Strategy

Long only, daily bars: enter at the next open when `close > SMA200` and `RSI(2) < 10`. Initial stop
`close - 2*ATR(14)`. Exit at the next open when `close > SMA5` or after 10 bars; a stop hit exits at
`min(open, stop)` so gaps are not flattered.

## Risk guardrails (`core/risk.py`, constants, not settings)

- 1.0% of equity at risk per trade, measured to the stop; requested risk above that is clamped
- Max 5 open positions (pending tickets count toward the limit)
- No new tickets or approvals once daily drawdown from start-of-day equity reaches 2.0%
- No leverage: a single position never exceeds equity or available cash
- Backtests lag signals by one bar and charge slippage + commission on every fill

## Broker adapters

`LocalPaperBroker` is complete. `AlpacaPaperBroker` (alpaca-py, `paper=True`) and `IBKRBroker`
(ib_insync, TWS paper port 7497) are stubs with implementation notes; they raise `NotImplementedError`.
Keep the SQLite ticket queue and risk re-check in front of whichever adapter you finish.

## Caveats

- yfinance is unofficial and rate-limited. Data is cached per day in `data/cache/`.
- With `DATA_SOURCE=synthetic` the numbers are fake by design (random walk, no real edge); every
  result carries a `data_source` field and the UI shows a warning banner.
- Backtests run each ticker independently on its own equity; they are not a portfolio simulation
  of the 5-position limit.
- Research tool, not investment advice.
