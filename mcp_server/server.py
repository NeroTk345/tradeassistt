"""Read-only MCP server for TradeAssist (stdio transport, for Claude Desktop).

Exposes no tool that creates, approves or cancels trades. ``analyze_ticker``
returns the latest *stored* AI note and never calls the Claude API itself.

Run:  python -m mcp_server.server     (from the project root)
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402

from core.services import Services, _jsonable  # noqa: E402

logging.basicConfig(stream=sys.stderr, level=logging.WARNING)  # stdout is the MCP channel

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)

mcp = MCPServer(
    name="tradeassist",
    instructions=(
        "Read-only access to a local PAPER-trading research app. Tools report portfolio state, "
        "strategy screener output, backtest metrics and stored research notes. "
        "No tool can place, approve or modify trades; trade approval happens only in the Streamlit UI. "
        "Check each result's data_source: 'synthetic' means generated test data, not market data."
    ),
)

_services: Services | None = None


def services() -> Services:
    global _services
    if _services is None:
        _services = Services()
    return _services


@mcp.tool(annotations=READ_ONLY)
def get_portfolio() -> dict:
    """Paper account: cash, equity, open positions (marked at last close), pending trade tickets,
    daily drawdown, kill-switch status and the hard risk limits."""
    return services().portfolio()


@mcp.tool(annotations=READ_ONLY)
def run_screener(tickers: list[str] | None = None) -> dict:
    """Run the mean-reversion pullback screen (close > SMA200 and RSI(2) < 10).
    tickers: optional list of symbols; defaults to the configured large-cap universe.
    Returns setups sorted with active signals first, each with stop price and a preview size
    computed by the deterministic risk engine (1% equity risk)."""
    setups = services().screener(tickers)
    return {"signals": sum(1 for s in setups if s["signal"]), "setups": setups}


@mcp.tool(annotations=READ_ONLY)
def get_backtest_summary(tickers: list[str] | None = None, years: int = 6) -> dict:
    """Backtest metrics for the strategy (1-bar signal lag, next-open fills, 0.1% slippage + commission).
    Returns the cached summary from the UI if it matches tickers/years, otherwise runs one."""
    years = max(1, min(int(years), 20))
    return services().backtest_summary(tickers, years)


@mcp.tool(annotations=READ_ONLY)
def analyze_ticker(ticker: str) -> dict:
    """Technical snapshot for one ticker (signal state, RSI, SMA200, ATR stop, 20-day return,
    52-week range) plus the most recent stored AI risk note, if one was generated in the UI."""
    return services().analyze_ticker(ticker)


@mcp.tool(annotations=READ_ONLY)
def get_my_holdings(years: int = 5, rebalance: str = "none") -> dict:
    """The user's real holdings (entered in the UI): value per position at last close, weights, P&L vs
    purchase price, plus a historical backtest of the current mix vs the benchmark (SPY).
    rebalance: "none" (buy & hold) or "monthly". Note the result is hindsight-biased."""
    svc = services()
    view = svc.holdings_view()
    if not view["holdings"]:
        return {"holdings": [], "message": "No holdings entered yet (UI page 'Mijn portfolio')."}
    out = {"total_value": view["total_value"],
           "positions": view["valuation"].to_dict(orient="records"),
           "missing_prices": view["missing"]}
    try:
        out["backtest"] = svc.holdings_backtest_summary(max(1, min(int(years), 20)),
                                                        "monthly" if rebalance == "monthly" else "none")
    except Exception as exc:
        out["backtest_error"] = str(exc)
    return _jsonable(out)


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
