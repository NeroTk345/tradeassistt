import json
from datetime import date
from types import SimpleNamespace

import pytest

from ai.analyst import Analyst, NoteValidationError, mock_note, validate_note
from ai.store import ResearchStore
from core.broker import (AlpacaPaperBroker, BrokerError, IBKRBroker, LocalPaperBroker, RiskRejected,
                         make_broker)
from core.config import Settings


@pytest.fixture
def broker(tmp_path):
    return LocalPaperBroker(tmp_path / "t.db", initial_equity=100_000, slippage_pct=0.001, commission_pct=0.0005)


# ---------------------------------------------------------------- paper broker
def test_initial_account(broker):
    a = broker.get_account()
    assert a.cash == 100_000 and a.equity == 100_000 and a.paper
    assert a.open_positions == 0 and not a.kill_switch


def test_ticket_is_sized_by_risk_engine_not_caller(broker):
    t = broker.create_ticket("aapl", entry_price=100.0, stop_price=95.0, rationale="test")
    assert t.status == "PENDING" and t.ticker == "AAPL"
    assert t.qty == 200  # 1% of 100k / $5 stop distance
    assert t.risk_amount == pytest.approx(1000.0)


def test_approve_fills_with_slippage_and_commission(broker):
    t = broker.create_ticket("MSFT", 100.0, 95.0)
    f = broker.approve_ticket(t.id, fill_price=100.0, prices={"MSFT": 100.0})
    assert f.price == pytest.approx(100.1)
    assert f.qty <= 200 and (f.price - 95.0) * f.qty <= 1000 + 1e-6
    a = broker.get_account({"MSFT": 100.1})
    assert a.cash == pytest.approx(100_000 - f.price * f.qty - f.commission)
    assert broker.get_ticket(t.id).status == "FILLED"
    assert [p.ticker for p in broker.get_positions()] == ["MSFT"]


def test_persistence_across_instances(tmp_path):
    b1 = LocalPaperBroker(tmp_path / "p.db")
    t = b1.create_ticket("KO", 60.0, 58.0)
    b1.approve_ticket(t.id, 60.0)
    b2 = LocalPaperBroker(tmp_path / "p.db", initial_equity=5)  # initial equity ignored once created
    assert b2.get_account().initial_equity == 100_000
    assert len(b2.get_positions()) == 1 and len(b2.list_fills()) == 1


def test_cannot_approve_twice_or_approve_rejected(broker):
    t = broker.create_ticket("PG", 150.0, 145.0)
    broker.approve_ticket(t.id, 150.0)
    with pytest.raises(BrokerError):
        broker.approve_ticket(t.id, 150.0)
    t2 = broker.create_ticket("KO", 60.0, 58.0)
    broker.reject_ticket(t2.id, "nope")
    with pytest.raises(BrokerError):
        broker.approve_ticket(t2.id, 60.0)


def test_duplicate_pending_and_held_ticker_rejected(broker):
    t = broker.create_ticket("JPM", 200.0, 190.0)
    with pytest.raises(RiskRejected):
        broker.create_ticket("JPM", 200.0, 190.0)
    broker.approve_ticket(t.id, 200.0)
    with pytest.raises(RiskRejected, match="Already holding"):
        broker.create_ticket("JPM", 200.0, 190.0)


def test_max_five_positions_including_pending(broker):
    for i, tk in enumerate(["A", "B", "C", "D", "E"]):
        broker.create_ticket(tk, 50.0, 49.0)
    with pytest.raises(RiskRejected, match="Max open positions"):
        broker.create_ticket("F", 50.0, 49.0)


def test_close_position_realizes_pnl(broker):
    t = broker.create_ticket("XOM", 100.0, 95.0)
    buy = broker.approve_ticket(t.id, 100.0)
    sell = broker.close_position("XOM", 110.0)
    assert sell.realized_pnl == pytest.approx((110 * 0.999 - buy.price) * buy.qty - sell.commission - buy.commission)
    assert broker.get_positions() == []


def test_daily_kill_switch_blocks_new_tickets_and_approvals(tmp_path):
    b = LocalPaperBroker(tmp_path / "k.db", today=lambda: date(2026, 1, 5))
    t = b.create_ticket("NVDA", 100.0, 95.0)
    b.approve_ticket(t.id, 100.0, prices={"NVDA": 100.0})
    # start of day equity already recorded (~100k). Create a pending ticket, then crash the price.
    pending = b.create_ticket("META", 300.0, 290.0, prices={"NVDA": 100.0})
    crash = {"NVDA": 85.0}  # 200 shares * ~15 = ~3000 loss => ~3% drawdown
    acct = b.get_account(crash)
    assert acct.kill_switch and acct.daily_drawdown >= 0.02
    with pytest.raises(RiskRejected, match="kill-switch"):
        b.create_ticket("AMZN", 100.0, 95.0, prices=crash)
    with pytest.raises(RiskRejected, match="kill-switch"):
        b.approve_ticket(pending.id, 300.0, prices=crash)
    assert b.get_ticket(pending.id).status == "REJECTED"


def test_kill_switch_resets_next_day(tmp_path):
    day = {"d": date(2026, 1, 5)}
    b = LocalPaperBroker(tmp_path / "r.db", today=lambda: day["d"])
    t = b.create_ticket("NVDA", 100.0, 95.0)
    b.approve_ticket(t.id, 100.0, prices={"NVDA": 100.0})
    assert b.get_account({"NVDA": 85.0}).kill_switch
    day["d"] = date(2026, 1, 6)
    assert not b.get_account({"NVDA": 85.0}).kill_switch


def test_stops_triggered_reports_but_does_not_sell(broker):
    t = broker.create_ticket("HD", 100.0, 95.0)
    broker.approve_ticket(t.id, 100.0)
    hits = broker.stops_triggered({"HD": 94.0})
    assert [p.ticker for p in hits] == ["HD"]
    assert len(broker.get_positions()) == 1


def test_live_mode_and_stubs_refused():
    live = Settings(paper_trading=False)
    with pytest.raises(BrokerError):
        make_broker(live)
    with pytest.raises(BrokerError):
        AlpacaPaperBroker(live)
    stub = IBKRBroker(Settings(paper_trading=True))
    with pytest.raises(NotImplementedError):
        stub.get_account()


# ---------------------------------------------------------------- AI analyst
SETUP = {"ticker": "AAPL", "as_of": "2026-12-11", "signal": True, "close": 200.0, "rsi": 6.5,
         "sma_trend": 180.0, "atr": 4.0, "trend_ok": True, "stop_price": 192.0,
         "stop_distance_pct": 0.04, "data_source": "synthetic"}

VALID = {"setup_summary": "Oversold in uptrend.", "bull_case": ["Uptrend intact."],
         "bear_case": ["Could keep falling."], "key_risks": ["Earnings next week."],
         "event_risk_flags": ["earnings"], "risk_rating": "medium",
         "recommendation": "caution", "confidence": "medium"}


class FakeClient:
    def __init__(self, payload=None, stop_reason="end_turn", raise_exc=None):
        self.calls = []
        self.payload, self.stop_reason, self.raise_exc = payload, stop_reason, raise_exc
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        if self.raise_exc:
            raise self.raise_exc
        content = [SimpleNamespace(type="thinking", thinking=""),
                   SimpleNamespace(type="text", text=json.dumps(self.payload))]
        return SimpleNamespace(stop_reason=self.stop_reason, content=content, model="claude-opus-5-5",
                               stop_details=SimpleNamespace(category="other") if self.stop_reason == "refusal" else None)


def test_mock_mode_without_key():
    a = Analyst(api_key=None)
    assert a.mode == "mock"
    note = a.analyze("AAPL", SETUP, [])
    assert note["mode"] == "mock"
    validate_note(note)  # mock notes satisfy the same schema


def test_mock_note_avoids_when_no_signal():
    assert mock_note("X", SETUP | {"signal": False})["recommendation"] == "avoid"


def test_claude_mode_structured_output():
    fake = FakeClient(payload=VALID)
    note = Analyst(client=fake).analyze("aapl", SETUP, ["Apple hits record"])
    assert note["mode"] == "claude" and note["ticker"] == "AAPL" and note["risk_rating"] == "medium"
    call = fake.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert "Apple hits record" in call["messages"][0]["content"]
    assert "never propose position sizes" in call["system"]


def test_ai_cannot_inject_size_or_order_fields():
    fake = FakeClient(payload=VALID | {"qty": 10_000, "order": "BUY NOW"})
    note = Analyst(client=fake).analyze("AAPL", SETUP)
    assert "qty" not in note and "order" not in note


def test_invalid_output_falls_back_to_mock():
    note = Analyst(client=FakeClient(payload=VALID | {"risk_rating": "extreme"})).analyze("AAPL", SETUP)
    assert note["mode"] == "mock" and "mislukt" in note["mock_reason"]


def test_refusal_and_api_errors_fall_back_to_mock():
    assert Analyst(client=FakeClient(payload=VALID, stop_reason="refusal")).analyze("A", SETUP)["mode"] == "mock"
    note = Analyst(client=FakeClient(raise_exc=ConnectionError("down"))).analyze("A", SETUP)
    assert note["mode"] == "mock" and "down" in note["mock_reason"]


def test_validate_note_rejects_missing_keys():
    with pytest.raises(NoteValidationError):
        validate_note({"setup_summary": "x"})


def test_research_store_roundtrip(tmp_path):
    s = ResearchStore(tmp_path / "n.db")
    assert s.latest("AAPL") is None
    s.save(mock_note("AAPL", SETUP))
    s.save(mock_note("AAPL", SETUP | {"signal": False}))
    assert s.latest("aapl")["recommendation"] == "avoid"


def test_ai_module_does_not_import_broker():
    import ai.analyst as m
    src = open(m.__file__).read()
    assert "core.broker" not in src and "approve_ticket" not in src
