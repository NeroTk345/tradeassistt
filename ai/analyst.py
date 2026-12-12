"""Qualitative research with Claude. Strictly advisory.

The analyst receives numbers computed by ``core/`` and returns a structured
RiskNote. Its schema has NO quantity, size, price-target or order fields, and any
extra keys are dropped during validation. Without ANTHROPIC_API_KEY (or on any
API failure / refusal) it returns a deterministic rule-based note with mode="mock".
"""
from __future__ import annotations

import json
import logging
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"

RISK_NOTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "setup_summary": {"type": "string"},
        "bull_case": {"type": "array", "items": {"type": "string"}},
        "bear_case": {"type": "array", "items": {"type": "string"}},
        "key_risks": {"type": "array", "items": {"type": "string"}},
        "event_risk_flags": {"type": "array", "items": {"type": "string"}},
        "risk_rating": {"type": "string", "enum": ["low", "medium", "high"]},
        "recommendation": {"type": "string", "enum": ["proceed_to_review", "caution", "avoid"]},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    },
    "required": ["setup_summary", "bull_case", "bear_case", "key_risks", "event_risk_flags",
                 "risk_rating", "recommendation", "confidence"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You are a risk analyst reviewing a systematic mean-reversion pullback setup for a human trader \
who will make the final decision on a paper trade.

Rules:
- All numbers you are given (prices, RSI, ATR, stop) were computed deterministically and are authoritative. \
Do not recompute them, and never propose position sizes, share quantities, price targets or orders.
- Your job is qualitative: summarize the setup in plain language, give the strongest bull and bear arguments, \
and flag risks the indicators cannot see (earnings dates, macro events, sector news, regulatory issues, \
gap risk, crowded trades) based on the headlines provided.
- If the headlines are empty or uninformative, say so instead of inventing news.
- "proceed_to_review" means nothing in your review argues against the human reviewing this trade; \
"caution" means notable risks; "avoid" means a concrete reason the setup is likely invalid \
(e.g. the pullback is driven by fundamental bad news rather than noise).
- Keep each list item to one sentence. 2-4 items per list."""

_LIST_KEYS = ("bull_case", "bear_case", "key_risks", "event_risk_flags")
_ENUMS = {k: set(RISK_NOTE_SCHEMA["properties"][k]["enum"]) for k in ("risk_rating", "recommendation", "confidence")}


class NoteValidationError(ValueError):
    pass


def validate_note(raw: dict) -> dict:
    """Return a clean note containing only schema keys. Raise NoteValidationError if invalid."""
    if not isinstance(raw, dict):
        raise NoteValidationError("note is not an object")
    missing = [k for k in RISK_NOTE_SCHEMA["required"] if k not in raw]
    if missing:
        raise NoteValidationError(f"missing keys: {missing}")
    clean: dict[str, Any] = {"setup_summary": str(raw["setup_summary"]).strip()}
    for k in _LIST_KEYS:
        if not isinstance(raw[k], list):
            raise NoteValidationError(f"{k} must be a list")
        clean[k] = [str(x).strip() for x in raw[k] if str(x).strip()]
    for k, allowed in _ENUMS.items():
        if raw[k] not in allowed:
            raise NoteValidationError(f"{k}={raw[k]!r} not in {sorted(allowed)}")
        clean[k] = raw[k]
    return clean


def mock_note(ticker: str, setup: dict, headlines: list[str] | None = None, reason: str = "no API key") -> dict:
    """Deterministic rule-based note so the app is fully usable offline."""
    rsi = float(setup.get("rsi", 50))
    stop_pct = float(setup.get("stop_distance_pct", 0.05))
    signal = bool(setup.get("signal"))
    trend_ok = bool(setup.get("trend_ok", True))

    risks = [f"Stop is {stop_pct:.1%} below entry; a gap through it loses more than the planned 1%."]
    if stop_pct > 0.08:
        risks.append("Wide ATR stop implies elevated volatility and a small position size.")
    if rsi < 3:
        risks.append("Extremely oversold readings can reflect news-driven selling, not noise.")
    rating = "high" if stop_pct > 0.08 or rsi < 3 else "medium" if stop_pct > 0.05 else "low"
    if not signal or not trend_ok:
        rec = "avoid"
    else:
        rec = "caution" if rating == "high" else "proceed_to_review"
    return {
        "ticker": ticker.upper(),
        "mode": "mock",
        "mock_reason": reason,
        "setup_summary": (
            f"{ticker.upper()} {'triggers' if signal else 'does not trigger'} the pullback rule: "
            f"RSI(2)={rsi:.1f}, trend filter {'passed' if trend_ok else 'failed'}, "
            f"stop {stop_pct:.1%} below the last close."
        ),
        "bull_case": ["Short-term oversold within a long-term uptrend historically tends to mean-revert."]
        if trend_ok else [],
        "bear_case": ["Rule-based note: no news or fundamentals were reviewed."],
        "key_risks": risks,
        "event_risk_flags": ["Headlines not analyzed in mock mode."] if headlines else ["No headlines available."],
        "risk_rating": rating,
        "recommendation": rec,
        "confidence": "low",
    }


def _user_prompt(ticker: str, setup: dict, headlines: list[str]) -> str:
    facts = {k: setup.get(k) for k in ("as_of", "signal", "close", "rsi", "sma_trend", "atr", "trend_ok",
                                       "stop_price", "stop_distance_pct", "data_source")}
    news = "\n".join(f"- {h}" for h in headlines) if headlines else "(no headlines available)"
    return (f"Ticker: {ticker.upper()}\n\nDeterministic setup data (JSON):\n{json.dumps(facts, indent=2)}\n\n"
            f"Strategy: buy next open when close > SMA200 and RSI(2) < 10; stop = close - 2*ATR(14); "
            f"exit when close > SMA5 or after 10 bars.\n\nRecent headlines:\n{news}\n\n"
            f"Write the risk note.")


class Analyst:
    def __init__(self, api_key: str | None = None, model: str = DEFAULT_MODEL, client: Any | None = None,
                 use_fallbacks: bool = True):
        self.model = model
        self.use_fallbacks = use_fallbacks
        self.client = client
        if self.client is None and api_key:
            import anthropic

            self.client = anthropic.Anthropic(api_key=api_key)

    @property
    def mode(self) -> str:
        return "claude" if self.client is not None else "mock"

    def analyze(self, ticker: str, setup: dict, headlines: list[str] | None = None) -> dict:
        headlines = headlines or []
        if self.client is None:
            return mock_note(ticker, setup, headlines)
        try:
            return self._call_claude(ticker, setup, headlines)
        except Exception as exc:  # never let research break the trading workflow
            log.warning("Claude analysis failed for %s: %s", ticker, exc)
            return mock_note(ticker, setup, headlines, reason=f"Claude call failed: {type(exc).__name__}: {exc}")

    def _call_claude(self, ticker: str, setup: dict, headlines: list[str]) -> dict:
        import anthropic

        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": _user_prompt(ticker, setup, headlines)}],
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": RISK_NOTE_SCHEMA}},
        )
        try:
            if self.use_fallbacks:
                # server-side refusal fallback: on a policy decline the API reroutes to another model
                resp = self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            else:
                resp = self.client.messages.create(**kwargs)
        except anthropic.AuthenticationError as exc:
            raise RuntimeError("invalid ANTHROPIC_API_KEY") from exc
        except anthropic.RateLimitError as exc:
            raise RuntimeError("rate limited after SDK retries") from exc
        except anthropic.APIStatusError as exc:
            raise RuntimeError(f"API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise RuntimeError("could not reach the Anthropic API") from exc

        if resp.stop_reason == "refusal":
            cat = getattr(getattr(resp, "stop_details", None), "category", None)
            return mock_note(ticker, setup, headlines, reason=f"Claude declined (category={cat})")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError("response truncated at max_tokens")
        text = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), None)
        if text is None:
            raise RuntimeError("no text block in response")
        note = validate_note(json.loads(text))
        return {"ticker": ticker.upper(), "mode": "claude", "model": getattr(resp, "model", self.model), **note}
