"""End-to-end smoke tests: Streamlit app renders, MCP server initializes and its tools run.

Uses DATA_SOURCE=synthetic and a temp DB so it runs offline and never touches real state.
"""
import asyncio
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def offline_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_SOURCE", "synthetic")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "smoke.db"))
    monkeypatch.setenv("PAPER_TRADING", "true")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    import core.services as services

    monkeypatch.setattr(services, "BACKTEST_CACHE", tmp_path / "bt.json")
    return tmp_path


def test_services_end_to_end(offline_env):
    from core.services import Services

    svc = Services()
    setups = svc.screener(["AAPL", "MSFT", "NVDA", "JPM", "KO", "PG", "XOM", "COST"])
    assert all(s["data_source"] == "synthetic" for s in setups)
    bt = svc.backtest(["AAPL", "MSFT"], years=4)
    assert bt["aggregate"]["total_trades"] >= 0 and bt["assumptions"]["signal_lag_bars"] == 1
    assert svc.backtest_summary(["MSFT", "AAPL"], 4)["cached"] is True
    snap = svc.analyze_ticker("AAPL")
    assert snap["latest_ai_note"] is None
    note = svc.research("AAPL", snap["setup"])
    assert note["mode"] == "mock"
    assert svc.analyze_ticker("AAPL")["latest_ai_note"]["mode"] == "mock"
    # ticket flow from a (forced) signal
    s = dict(snap["setup"], signal=True)
    t = svc.create_ticket_from_setup(s, note)
    assert t.status == "PENDING" and t.ai_note["mode"] == "mock"
    pf = svc.portfolio()
    assert pf["mode"] == "PAPER" and len(pf["pending_tickets"]) == 1
    json.dumps(pf)


def test_mcp_server_tools(offline_env):
    import mcp_server.server as server

    server._services = None
    tools = asyncio.run(server.mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {"get_portfolio", "run_screener", "get_backtest_summary", "analyze_ticker"}
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)

    async def call(name, args):
        res = await server.mcp.call_tool(name, args)
        assert not res.is_error, res
        return res

    asyncio.run(call("get_portfolio", {}))
    asyncio.run(call("run_screener", {"tickers": ["AAPL", "KO"]}))
    asyncio.run(call("get_backtest_summary", {"tickers": ["AAPL"], "years": 3}))
    asyncio.run(call("analyze_ticker", {"ticker": "msft"}))


def test_streamlit_app_renders(offline_env):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    assert any("PAPER TRADING MODE" in s.value for s in at.success)
    # click "Run screener" and "Run backtest"
    next(b for b in at.button if b.label == "Run screener").click().run()
    assert not at.exception, at.exception
    next(b for b in at.button if b.label == "Run backtest").click().run()
    assert not at.exception, at.exception
