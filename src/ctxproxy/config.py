"""Runtime configuration (env vars, CTXPROXY_* prefix)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(f"CTXPROXY_{name}", default)


@dataclass
class Settings:
    upstream: str = field(default_factory=lambda: _env("UPSTREAM", "https://api.anthropic.com").rstrip("/"))
    host: str = field(default_factory=lambda: _env("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(_env("PORT", "8787")))
    policy: str = field(default_factory=lambda: _env("POLICY", "relevance"))
    # Hysteresis band: compress only when above HIGH, and then down to LOW.
    # Between compaction events the elision set is frozen so the prompt prefix
    # stays byte-identical and the provider prompt cache keeps hitting.
    high_water: int = field(default_factory=lambda: int(_env("HIGH_WATER", "60000")))
    low_water: int = field(default_factory=lambda: int(_env("LOW_WATER", "40000")))
    exclude_tools: frozenset[str] = field(default_factory=lambda: frozenset(
        name.strip() for name in _env("EXCLUDE_TOOLS", "").split(",") if name.strip()
    ))
    keep_tail: int = field(default_factory=lambda: int(_env("KEEP_TAIL", "8")))
    db_path: Path = field(default_factory=lambda: Path(os.path.expanduser(_env("DB", "~/.ctxproxy/ledger.db"))))
    exact_counting: bool = field(default_factory=lambda: _env("EXACT_COUNTING", "1") == "1")
    log_level: str = field(default_factory=lambda: _env("LOG_LEVEL", "info"))
    # If set, every incoming request body is written here as JSON (for replaying
    # real sessions through the eval harness). Off by default: bodies contain your code.
    record_dir: Path | None = field(default_factory=lambda: Path(os.path.expanduser(_env("RECORD", ""))) if _env("RECORD", "") else None)

    def __post_init__(self) -> None:
        if self.low_water < 0 or self.keep_tail < 0:
            raise ValueError("CTXPROXY_LOW_WATER and CTXPROXY_KEEP_TAIL must be nonnegative")
        if self.low_water >= self.high_water:
            raise ValueError("CTXPROXY_LOW_WATER must be below CTXPROXY_HIGH_WATER")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if self.record_dir:
            self.record_dir.mkdir(parents=True, exist_ok=True)
