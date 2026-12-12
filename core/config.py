"""Settings loaded from .env. PAPER_TRADING defaults to True and is the only supported mode."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env", override=False)

DEFAULT_UNIVERSE = [
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "JPM", "V", "UNH", "XOM",
    "JNJ", "PG", "MA", "HD", "COST", "KO", "PEP", "WMT", "BAC", "AVGO",
]


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    paper_trading: bool = True
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-opus-5-5"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-flash-latest"
    ai_provider: str = "auto"  # auto | gemini | claude | mock
    benchmark: str = "SPY"
    data_source: str = "yfinance"
    initial_equity: float = 100_000.0
    db_path: Path = PROJECT_ROOT / "data" / "tradeassist.db"
    slippage_pct: float = 0.001
    commission_pct: float = 0.0005
    universe: list[str] = field(default_factory=lambda: list(DEFAULT_UNIVERSE))

    @property
    def resolved_ai_provider(self) -> str:
        """auto: Gemini (free tier) if a key is set, else Claude if a key is set, else mock."""
        if self.ai_provider == "gemini" and self.gemini_api_key:
            return "gemini"
        if self.ai_provider == "claude" and self.anthropic_api_key:
            return "claude"
        if self.ai_provider == "auto":
            if self.gemini_api_key:
                return "gemini"
            if self.anthropic_api_key:
                return "claude"
        return "mock"

    @property
    def ai_enabled(self) -> bool:
        return self.resolved_ai_provider != "mock"


def load_settings() -> Settings:
    db = Path(os.getenv("DB_PATH", "data/tradeassist.db"))
    if not db.is_absolute():
        db = PROJECT_ROOT / db
    source = os.getenv("DATA_SOURCE", "yfinance").strip().lower()
    if source not in {"yfinance", "synthetic", "auto"}:
        raise ValueError(f"DATA_SOURCE must be yfinance|synthetic|auto, got {source!r}")
    return Settings(
        paper_trading=_bool(os.getenv("PAPER_TRADING"), True),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY") or None,
        anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-opus-5-5"),
        gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-flash-latest"),
        ai_provider=os.getenv("AI_PROVIDER", "auto").strip().lower(),
        benchmark=os.getenv("BENCHMARK", "SPY").strip().upper(),
        data_source=source,
        initial_equity=float(os.getenv("INITIAL_EQUITY", "100000")),
        db_path=db,
        slippage_pct=float(os.getenv("SLIPPAGE_PCT", "0.001")),
        commission_pct=float(os.getenv("COMMISSION_PCT", "0.0005")),
    )
