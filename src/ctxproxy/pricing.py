"""Per-model pricing and cost computation from provider `usage` objects.

Prices are USD per 1M tokens (Anthropic first-party API, cached 2026-06).
Cache reads bill at 0.1x input (0.025x on claude-fable-5-1); cache writes at
1.25x (5-minute TTL). Unknown models fall back to the Sonnet 5 row so the
report never shows $0 for a real request.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float
    cache_write: float


_PRICES: dict[str, Price] = {
    "claude-fable-5-1": Price(10.0, 50.0, 0.25, 12.5),
    "claude-fable-5": Price(10.0, 50.0, 1.0, 12.5),
    "claude-opus-5": Price(5.0, 25.0, 0.5, 6.25),
    "claude-opus-4-8": Price(5.0, 25.0, 0.5, 6.25),
    "claude-opus-4-7": Price(5.0, 25.0, 0.5, 6.25),
    "claude-opus-4-6": Price(5.0, 25.0, 0.5, 6.25),
    "claude-sonnet-5": Price(2.0, 10.0, 0.2, 2.5),
    "claude-sonnet-4-6": Price(3.0, 15.0, 0.3, 3.75),
    "claude-haiku-4-5": Price(1.0, 5.0, 0.1, 1.25),
}
_FALLBACK = _PRICES["claude-sonnet-5"]


def price_for(model: str | None) -> Price:
    if not model:
        return _FALLBACK
    m = model.lower()
    if m in _PRICES:
        return _PRICES[m]
    # tolerate dated suffixes / provider prefixes, longest key first
    for key in sorted(_PRICES, key=len, reverse=True):
        if key in m:
            return _PRICES[key]
    return _FALLBACK


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    @classmethod
    def from_api(cls, u: Mapping[str, Any] | None) -> "Usage":
        u = u or {}
        return cls(
            input_tokens=int(u.get("input_tokens") or 0),
            output_tokens=int(u.get("output_tokens") or 0),
            cache_read_input_tokens=int(u.get("cache_read_input_tokens") or 0),
            cache_creation_input_tokens=int(u.get("cache_creation_input_tokens") or 0),
        )

    def merge(self, other: "Usage") -> None:
        """message_start carries input-side usage; message_delta carries output."""
        self.input_tokens = max(self.input_tokens, other.input_tokens)
        self.output_tokens = max(self.output_tokens, other.output_tokens)
        self.cache_read_input_tokens = max(self.cache_read_input_tokens, other.cache_read_input_tokens)
        self.cache_creation_input_tokens = max(
            self.cache_creation_input_tokens, other.cache_creation_input_tokens
        )

    @property
    def prompt_tokens(self) -> int:
        """Total prompt size: uncached + cache write + cache read."""
        return self.input_tokens + self.cache_creation_input_tokens + self.cache_read_input_tokens

    @property
    def cache_hit_ratio(self) -> float:
        return self.cache_read_input_tokens / self.prompt_tokens if self.prompt_tokens else 0.0


def input_cost_usd(model: str | None, u: Usage) -> float:
    p = price_for(model)
    return (
        u.input_tokens * p.input
        + u.cache_creation_input_tokens * p.cache_write
        + u.cache_read_input_tokens * p.cache_read
    ) / 1_000_000


def output_cost_usd(model: str | None, u: Usage) -> float:
    return u.output_tokens * price_for(model).output / 1_000_000


def blended_input_rate(model: str | None, u: Usage) -> float:
    """USD per token actually paid on the prompt side of this request.

    Used to price the counterfactual: tokens we removed would most likely have
    been billed at the same blend of cached/uncached rates the session is
    already paying, not at full input price. That is the conservative number.
    """
    if u.prompt_tokens == 0:
        return price_for(model).input / 1_000_000
    return input_cost_usd(model, u) / u.prompt_tokens
