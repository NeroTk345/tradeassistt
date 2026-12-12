"""Qualitative research notes. Strictly advisory.

Providers:
  - "gemini": Google Gemini via REST (free tier key from aistudio.google.com)
  - "claude": Anthropic Claude via the official SDK (paid API)
  - "mock":   deterministic rule-based note, no network

The analyst receives numbers computed by ``core/`` and returns a structured
RiskNote. The schema has NO quantity, size, price-target or order fields, and
any extra keys are dropped during validation. On any failure (no key, HTTP
error, refusal, invalid JSON) it returns a mock note with ``mock_reason`` set.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Callable

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_GEMINI_MODEL = "gemini-flash-latest"
GEMINI_FALLBACK_MODEL = "gemini-2.5-flash"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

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
- Keep each list item to one sentence. 2-4 items per list.
- Write every text value in Dutch. Keep the enum values exactly as specified (English)."""

_LIST_KEYS = ("bull_case", "bear_case", "key_risks", "event_risk_flags")
_ENUMS = {k: set(RISK_NOTE_SCHEMA["properties"][k]["enum"]) for k in ("risk_rating", "recommendation", "confidence")}


class NoteValidationError(ValueError):
    pass


class ProviderDeclined(RuntimeError):
    """The model declined or was blocked by a safety filter."""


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


def mock_note(ticker: str, setup: dict, headlines: list[str] | None = None, reason: str = "geen AI-key ingesteld") -> dict:
    """Deterministic rule-based note so the app is fully usable offline and for free."""
    rsi = float(setup.get("rsi", 50))
    stop_pct = float(setup.get("stop_distance_pct", 0.05))
    signal = bool(setup.get("signal"))
    trend_ok = bool(setup.get("trend_ok", True))

    risks = [f"De stop ligt {stop_pct:.1%} onder de koers; een gap erdoorheen kost meer dan de geplande 1%."]
    if stop_pct > 0.08:
        risks.append("Brede ATR-stop wijst op hoge volatiliteit en dus een kleine positie.")
    if rsi < 3:
        risks.append("Extreem oversold kan door nieuws komen in plaats van ruis.")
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
            f"{ticker.upper()} {'geeft' if signal else 'geeft geen'} pullback-signaal: "
            f"RSI(2)={rsi:.1f}, trendfilter {'gehaald' if trend_ok else 'niet gehaald'}, "
            f"stop {stop_pct:.1%} onder de laatste slotkoers."
        ),
        "bull_case": ["Kortstondig oversold binnen een lange-termijn uptrend herstelt historisch vaak."]
        if trend_ok else [],
        "bear_case": ["Regelgebaseerde notitie: nieuws en fundamentals zijn niet bekeken."],
        "key_risks": risks,
        "event_risk_flags": ["Nieuws niet geanalyseerd in mock-modus."] if headlines else ["Geen nieuws beschikbaar."],
        "risk_rating": rating,
        "recommendation": rec,
        "confidence": "low",
    }


def user_prompt(ticker: str, setup: dict, headlines: list[str]) -> str:
    facts = {k: setup.get(k) for k in ("as_of", "signal", "close", "rsi", "sma_trend", "atr", "trend_ok",
                                       "stop_price", "stop_distance_pct", "data_source")}
    news = "\n".join(f"- {h}" for h in headlines) if headlines else "(no headlines available)"
    return (f"Ticker: {ticker.upper()}\n\nDeterministic setup data (JSON):\n{json.dumps(facts, indent=2)}\n\n"
            f"Strategy: buy next open when close > SMA200 and RSI(2) < 10; stop = close - 2*ATR(14); "
            f"exit when close > SMA5 or after 10 bars.\n\nRecent headlines:\n{news}\n\n"
            f"Write the risk note.")


def gemini_schema(schema: dict) -> dict:
    """Convert our JSON schema to Gemini's OpenAPI subset (uppercase types, no additionalProperties)."""
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k == "additionalProperties":
            continue
        if k == "type":
            out[k] = str(v).upper()
        elif k == "properties":
            out[k] = {name: gemini_schema(sub) for name, sub in v.items()}
        elif k == "items":
            out[k] = gemini_schema(v)
        else:
            out[k] = v
    return out


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str, model: str = DEFAULT_GEMINI_MODEL,
                 http_post: Callable[..., Any] | None = None, timeout: float = 60.0):
        self.api_key, self.model, self.timeout = api_key, model, timeout
        if http_post is None:
            import requests

            http_post = requests.post
        self._post = http_post

    def _request(self, model: str, body: dict):
        return self._post(GEMINI_URL.format(model=model), json=body, timeout=self.timeout,
                          headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"})

    def generate(self, ticker: str, setup: dict, headlines: list[str]) -> tuple[dict, str]:
        body = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt(ticker, setup, headlines)}]}],
            "generationConfig": {"responseMimeType": "application/json",
                                 "responseSchema": gemini_schema(RISK_NOTE_SCHEMA)},
        }
        model = self.model
        resp = self._request(model, body)
        if resp.status_code == 404 and model != GEMINI_FALLBACK_MODEL:  # alias retired -> pinned model
            model = GEMINI_FALLBACK_MODEL
            resp = self._request(model, body)
        if resp.status_code == 429:
            raise RuntimeError("Gemini gratis limiet bereikt, probeer het over een minuut opnieuw")
        if resp.status_code in (400, 401, 403):
            raise RuntimeError(f"Gemini weigert de key of het verzoek (HTTP {resp.status_code})")
        if resp.status_code >= 300:
            raise RuntimeError(f"Gemini HTTP {resp.status_code}")
        data = resp.json()
        if (data.get("promptFeedback") or {}).get("blockReason"):
            raise ProviderDeclined(f"blocked: {data['promptFeedback']['blockReason']}")
        cands = data.get("candidates") or []
        if not cands:
            raise RuntimeError("Gemini gaf geen antwoord")
        finish = cands[0].get("finishReason", "STOP")
        if finish in {"SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"}:
            raise ProviderDeclined(f"finishReason={finish}")
        if finish == "MAX_TOKENS":
            raise RuntimeError("Gemini antwoord afgekapt")
        text = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))
        return validate_note(json.loads(text)), model


class ClaudeProvider:
    name = "claude"

    def __init__(self, api_key: str | None = None, model: str = DEFAULT_MODEL, client: Any | None = None,
                 use_fallbacks: bool | None = None):
        self.model = model
        # Haiku has no server-side refusal fallback; sending the parameter there would 400.
        self.use_fallbacks = (not model.startswith("claude-haiku")) if use_fallbacks is None else use_fallbacks
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=api_key)
        self.client = client

    def generate(self, ticker: str, setup: dict, headlines: list[str]) -> tuple[dict, str]:
        import anthropic

        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt(ticker, setup, headlines)}],
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": RISK_NOTE_SCHEMA}},
        )
        try:
            if self.use_fallbacks:
                resp = self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            else:
                resp = self.client.messages.create(**kwargs)
        except anthropic.AuthenticationError as exc:
            raise RuntimeError("ongeldige ANTHROPIC_API_KEY") from exc
        except anthropic.RateLimitError as exc:
            raise RuntimeError("Claude rate limit bereikt") from exc
        except anthropic.APIStatusError as exc:
            raise RuntimeError(f"Claude API fout {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise RuntimeError("kan de Anthropic API niet bereiken") from exc

        if resp.stop_reason == "refusal":
            cat = getattr(getattr(resp, "stop_details", None), "category", None)
            raise ProviderDeclined(f"Claude weigerde (category={cat})")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError("antwoord afgekapt op max_tokens")
        text = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), None)
        if text is None:
            raise RuntimeError("geen tekst in antwoord")
        return validate_note(json.loads(text)), getattr(resp, "model", self.model)


class Analyst:
    """Facade used by the app. Pick a provider explicitly, or pass keys and let it resolve."""

    def __init__(self, api_key: str | None = None, model: str = DEFAULT_MODEL, client: Any | None = None,
                 use_fallbacks: bool | None = None, provider: Any | None = None):
        if provider is not None:
            self.provider = provider
        elif client is not None or api_key:
            self.provider = ClaudeProvider(api_key, model, client, use_fallbacks)
        else:
            self.provider = None

    @classmethod
    def from_settings(cls, settings) -> "Analyst":
        kind = settings.resolved_ai_provider
        if kind == "gemini":
            return cls(provider=GeminiProvider(settings.gemini_api_key, settings.gemini_model))
        if kind == "claude":
            return cls(provider=ClaudeProvider(settings.anthropic_api_key, settings.anthropic_model))
        return cls()

    @property
    def mode(self) -> str:
        return self.provider.name if self.provider is not None else "mock"

    def analyze(self, ticker: str, setup: dict, headlines: list[str] | None = None) -> dict:
        headlines = headlines or []
        if self.provider is None:
            return mock_note(ticker, setup, headlines)
        try:
            note, model = self.provider.generate(ticker, setup, headlines)
        except ProviderDeclined as exc:
            return mock_note(ticker, setup, headlines, reason=f"{self.mode} weigerde: {exc}")
        except Exception as exc:  # never let research break the trading workflow
            log.warning("%s analysis failed for %s: %s", self.mode, ticker, exc)
            return mock_note(ticker, setup, headlines, reason=f"{self.mode} mislukt: {exc}")
        return {"ticker": ticker.upper(), "mode": self.mode, "model": model, **note}
