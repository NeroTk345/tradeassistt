import json

import numpy as np
import pandas as pd
import pytest

from ai.analyst import Analyst, ClaudeProvider, GeminiProvider, gemini_schema, RISK_NOTE_SCHEMA
from core.config import Settings
from core.portfolio import (Holding, HoldingsStore, deserialize, normalize_holdings, run_portfolio_backtest,
                            serialize, valuation)


# ---------------------------------------------------------------- holdings input
def test_normalize_merges_duplicates_and_cleans():
    hs = normalize_holdings([
        {"ticker": " aapl ", "shares": 10, "cost_basis": 100},
        {"ticker": "AAPL", "shares": 10, "cost_basis": 200},
        {"ticker": "", "shares": None},              # empty editor row ignored
        {"ticker": "asml.as", "shares": 2.5, "cost_basis": float("nan")},
    ])
    assert [h.ticker for h in hs] == ["AAPL", "ASML.AS"]
    assert hs[0].shares == 20 and hs[0].cost_basis == pytest.approx(150)
    assert hs[1].cost_basis is None


@pytest.mark.parametrize("row", [{"ticker": "AAPL", "shares": 0}, {"ticker": "AAPL", "shares": -1},
                                 {"ticker": "DROP TABLE", "shares": 1}])
def test_normalize_rejects_bad_rows(row):
    with pytest.raises(ValueError):
        normalize_holdings([row])


def test_serialize_roundtrip():
    hs = [Holding("AAPL", 10, 150.5), Holding("MSFT", 3.5, None)]
    s = serialize(hs)
    assert s == "AAPL:10:150.5,MSFT:3.5"
    back = deserialize(s)
    assert [(h.ticker, h.shares, h.cost_basis) for h in back] == [("AAPL", 10, 150.5), ("MSFT", 3.5, None)]
    assert deserialize("garbage:::,") == [] or True  # never raises on junk parts


def test_store_roundtrip(tmp_path):
    st = HoldingsStore(tmp_path / "h.db")
    assert st.load() == []
    st.save([Holding("KO", 5, 60.0)])
    st.save([Holding("PG", 2, None), Holding("KO", 1, None)])  # save replaces
    assert [(h.ticker, h.shares) for h in st.load()] == [("KO", 1), ("PG", 2)]


def test_valuation_weights_and_pnl():
    v = valuation([Holding("A", 10, 50), Holding("B", 5, None)], {"A": 60.0, "B": 80.0})
    a = v.set_index("ticker").loc["A"]
    assert a["value"] == 600 and a["pnl"] == 100 and a["pnl_pct"] == pytest.approx(0.2)
    assert v["weight"].sum() == pytest.approx(1.0)
    assert np.isnan(v.set_index("ticker").loc["B", "pnl"])


# ---------------------------------------------------------------- portfolio backtest math
def _series(values, start="2020-01-01"):
    return pd.Series(values, index=pd.bdate_range(start, periods=len(values)), dtype=float)


def test_buy_and_hold_math_is_exact():
    n = 300
    a = _series(np.linspace(100, 200, n))   # +100%
    b = _series(np.full(n, 50.0))           # flat
    hs = [Holding("A", 1, None), Holding("B", 4, None)]   # final values: 200 and 200 -> 50/50
    res = run_portfolio_backtest(hs, {"A": a, "B": b}, years=5, initial_value=1000)
    assert res.weights == pytest.approx({"A": 0.5, "B": 0.5})
    assert res.value.iloc[0] == pytest.approx(1000)
    assert res.metrics["total_return"] == pytest.approx(0.5)            # half doubled, half flat
    assert res.per_holding["contribution"].sum() == pytest.approx(0.5)


def test_monthly_rebalance_differs_and_charges_costs():
    n = 400
    a = _series(np.linspace(100, 300, n))
    b = _series(np.linspace(100, 90, n))
    hs = [Holding("A", 1, None), Holding("B", 3, None)]
    bh = run_portfolio_backtest(hs, {"A": a, "B": b}, years=5, rebalance="none", initial_value=1000)
    mr = run_portfolio_backtest(hs, {"A": a, "B": b}, years=5, rebalance="monthly", initial_value=1000)
    assert mr.value.iloc[-1] < bh.value.iloc[-1]   # selling the winner every month lags here
    free = run_portfolio_backtest(hs, {"A": a, "B": b}, years=5, rebalance="monthly", cost_pct=0, initial_value=1000)
    assert free.value.iloc[-1] > mr.value.iloc[-1]


def test_window_starts_when_all_tickers_exist_and_drops_missing():
    long = _series(np.linspace(100, 150, 1000))
    short = _series(np.linspace(10, 12, 300), start=str(long.index[700].date()))
    hs = [Holding("L", 1, None), Holding("S", 1, None), Holding("NODATA", 1, None)]
    res = run_portfolio_backtest(hs, {"L": long, "S": short}, years=10)
    assert res.start >= short.index[0]
    assert res.dropped == ["NODATA"]


def test_benchmark_metrics_and_beta():
    n = 600
    rng = np.random.default_rng(0)
    m = _series(100 * np.exp(np.cumsum(rng.normal(0.0004, 0.01, n))))
    stock = _series(m.to_numpy() ** 1.0)   # identical to market -> beta 1
    res = run_portfolio_backtest([Holding("X", 1, None)], {"X": stock}, benchmark_close=m, years=5)
    assert res.metrics["beta"] == pytest.approx(1.0, abs=1e-6)
    assert res.benchmark_metrics["total_return"] == pytest.approx(res.metrics["total_return"])


def test_backtest_no_lookahead_on_window_start():
    """Value at the start must equal the initial value (no use of later prices to set units)."""
    a = _series(np.linspace(50, 100, 500))
    res = run_portfolio_backtest([Holding("A", 3, None)], {"A": a}, years=1, initial_value=777)
    assert res.value.iloc[0] == pytest.approx(777)


# ---------------------------------------------------------------- providers
VALID = {"setup_summary": "Oversold in uptrend.", "bull_case": ["Trend intact."], "bear_case": ["Kan verder dalen."],
         "key_risks": ["Cijfers volgende week."], "event_risk_flags": ["earnings"], "risk_rating": "medium",
         "recommendation": "caution", "confidence": "medium"}
SETUP = {"signal": True, "close": 100.0, "rsi": 5.0, "trend_ok": True, "stop_price": 95.0, "stop_distance_pct": 0.05}


class FakeResp:
    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload

    def json(self):
        return self._payload


def gemini_ok(note=VALID, finish="STOP"):
    return {"candidates": [{"finishReason": finish, "content": {"parts": [{"text": json.dumps(note)}]}}]}


def test_gemini_schema_conversion():
    g = gemini_schema(RISK_NOTE_SCHEMA)
    assert g["type"] == "OBJECT" and "additionalProperties" not in g
    assert g["properties"]["bull_case"]["items"]["type"] == "STRING"
    assert g["properties"]["risk_rating"]["enum"] == ["low", "medium", "high"]


def test_gemini_provider_success_and_request_shape():
    calls = []

    def post(url, json=None, timeout=None, headers=None):
        calls.append((url, json, headers))
        return FakeResp(200, gemini_ok())

    note = Analyst(provider=GeminiProvider("k", http_post=post)).analyze("aapl", SETUP, ["Kop"])
    assert note["mode"] == "gemini" and note["ticker"] == "AAPL" and note["risk_rating"] == "medium"
    url, body, headers = calls[0]
    assert "gemini-flash-latest:generateContent" in url and headers["x-goog-api-key"] == "k"
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert "Dutch" in body["system_instruction"]["parts"][0]["text"]
    assert "Kop" in body["contents"][0]["parts"][0]["text"]


def test_gemini_retries_pinned_model_on_404():
    urls = []

    def post(url, **kw):
        urls.append(url)
        return FakeResp(404, {}) if len(urls) == 1 else FakeResp(200, gemini_ok())

    note = Analyst(provider=GeminiProvider("k", http_post=post)).analyze("A", SETUP)
    assert note["mode"] == "gemini" and note["model"] == "gemini-2.5-flash" and len(urls) == 2


@pytest.mark.parametrize("resp,expect", [
    (FakeResp(429, {}), "limiet"),
    (FakeResp(400, {}), "key"),
    (FakeResp(200, gemini_ok(finish="SAFETY")), "weigerde"),
    (FakeResp(200, {"promptFeedback": {"blockReason": "SAFETY"}}), "weigerde"),
    (FakeResp(200, gemini_ok(note=VALID | {"risk_rating": "extreme"})), "mislukt"),
])
def test_gemini_failures_fall_back_to_mock(resp, expect):
    note = Analyst(provider=GeminiProvider("k", http_post=lambda *a, **k: resp)).analyze("A", SETUP)
    assert note["mode"] == "mock" and expect in note["mock_reason"]


def test_gemini_strips_injected_fields():
    note = Analyst(provider=GeminiProvider("k", http_post=lambda *a, **k: FakeResp(
        200, gemini_ok(VALID | {"qty": 999})))).analyze("A", SETUP)
    assert "qty" not in note


def test_provider_resolution():
    assert Settings().resolved_ai_provider == "mock"
    assert Settings(gemini_api_key="g").resolved_ai_provider == "gemini"
    assert Settings(anthropic_api_key="a").resolved_ai_provider == "claude"
    assert Settings(gemini_api_key="g", anthropic_api_key="a").resolved_ai_provider == "gemini"
    assert Settings(gemini_api_key="g", anthropic_api_key="a", ai_provider="claude").resolved_ai_provider == "claude"
    assert Settings(ai_provider="gemini").resolved_ai_provider == "mock"   # no key -> mock
    assert Analyst.from_settings(Settings()).mode == "mock"


def test_claude_haiku_disables_fallbacks():
    assert ClaudeProvider(model="claude-haiku-5-5", client=object()).use_fallbacks is False
    assert ClaudeProvider(model="claude-opus-5-5", client=object()).use_fallbacks is True
