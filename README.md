# TradeAssist

Local stock research and **paper-trading** assistant.

- **Deterministic engine (`core/`)**: data, indicators, a mean-reversion pullback strategy, a
  look-ahead-free backtester, hard-coded risk limits and a SQLite paper broker.
- **AI (`ai/`)**: qualitative risk notes only, as strict structured JSON, in Dutch. Google Gemini
  (free tier) or Claude (paid), or rule-based mock notes without a key. The AI never sizes positions,
  never creates or approves orders.
- **Mijn portfolio**: enter your real holdings, see value, weights and concentration risk, and backtest
  the current mix against SPY (buy & hold or monthly rebalancing).
- **MCP server (`mcp_server/`)**: four read-only tools so you can query the app from Claude Desktop.
- **Streamlit UI (`app.py` + `ui/`)**: Dutch multipage app with a homepage, Mijn portfolio, Screener,
  Strategie-backtest, Paper trading (manual approval queue), AI research and Info. Nothing fills
  without your click.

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
| `GEMINI_API_KEY` | Optional, **free**: aistudio.google.com -> Get API key. Free tier prompts may be used by Google to improve its models; rate limits apply. |
| `ANTHROPIC_API_KEY` | Optional, paid (console.anthropic.com). |
| `AI_PROVIDER` | `auto` (Gemini if key, else Claude if key, else mock), `gemini`, `claude`, `mock`. |
| `BENCHMARK` | Benchmark for portfolio backtests, default `SPY`. |
| `PAPER_TRADING` | Must be `true`. The app refuses to start a broker otherwise. |
| `ANTHROPIC_MODEL` | Default `claude-opus-5-5`. |
| `DATA_SOURCE` | `yfinance` (real data, default), `synthetic` (offline, deterministic fake data), `auto` (yfinance, fall back to synthetic). |
| `INITIAL_EQUITY`, `DB_PATH` | Paper account size and SQLite location. |
| `SLIPPAGE_PCT`, `COMMISSION_PCT` | Cost assumptions for backtests and paper fills (0.001 / 0.0005). |

## Run

```bash
streamlit run app.py          # dashboard on http://localhost:8501
pytest                        # look-ahead, sizing, kill-switch, broker, AI providers, portfolio, every page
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
| `analyze_ticker(ticker)` | Technical snapshot + latest stored AI note. Makes no AI API call. |
| `get_my_holdings(years?, rebalance?)` | Your holdings, value, P&L and a backtest of the mix vs SPY |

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

## Streamlit Community Cloud

Deploy from GitHub: main file `app.py`, Python 3.12, secrets as TOML (`PAPER_TRADING = "true"`,
`DATA_SOURCE = "yfinance"`, optionally `GEMINI_API_KEY`). Every push to `main` redeploys.
The SQLite database is wiped on restart: holdings are also stored in the page link (`?p=AAPL:10:150,...`),
so bookmark it, or export CSV.

## Caveats

- Backtesting the stocks you hold today is hindsight-biased: you picked them knowing how they did.

- yfinance is unofficial and rate-limited. Data is cached per day in `data/cache/`.
- With `DATA_SOURCE=synthetic` the numbers are fake by design (random walk, no real edge); every
  result carries a `data_source` field and the UI shows a warning banner.
- Backtests run each ticker independently on its own equity; they are not a portfolio simulation
  of the 5-position limit.
- Research tool, not investment advice.
