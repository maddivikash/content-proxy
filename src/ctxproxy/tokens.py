"""Token estimation.

Ground truth is the provider's `usage` (or `count_tokens`). Locally we only
*estimate*, with a chars-per-token ratio that is re-calibrated from every
real response: ratio <- EMA(chars_sent / prompt_tokens_billed). The estimator
therefore converges on the actual tokenizer of whatever model is in use
instead of guessing. tiktoken is deliberately not used (wrong tokenizer).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

DEFAULT_CHARS_PER_TOKEN = 3.6  # reasonable prior for mixed English + code
_EMA_ALPHA = 0.3
_MIN_RATIO, _MAX_RATIO = 2.0, 6.0


def text_of(content: Any) -> str:
    """Flatten a Messages-API `content` (str or list of blocks) into text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            parts.append(str(block))
            continue
        t = block.get("type")
        if t == "text":
            parts.append(block.get("text", ""))
        elif t == "tool_use":
            parts.append(block.get("name", ""))
            parts.append(json.dumps(block.get("input", {}), sort_keys=True))
        elif t == "tool_result":
            parts.append(text_of(block.get("content")))
        elif t == "thinking":
            parts.append(block.get("thinking", ""))
        elif t in ("image", "document"):
            parts.append("[binary]")
        else:
            parts.append(json.dumps(block, sort_keys=True))
    return "\n".join(parts)


@dataclass
class TokenEstimator:
    chars_per_token: dict[str, float] = field(default_factory=dict)

    def ratio(self, model: str | None) -> float:
        return self.chars_per_token.get(model or "", DEFAULT_CHARS_PER_TOKEN)

    def estimate_text(self, text: str, model: str | None = None) -> int:
        if not text:
            return 0
        return max(1, math.ceil(len(text) / self.ratio(model)))

    def estimate_content(self, content: Any, model: str | None = None) -> int:
        return self.estimate_text(text_of(content), model)

    def estimate_request(self, body: dict[str, Any]) -> int:
        model = body.get("model")
        total = self.estimate_content(body.get("system"), model)
        for m in body.get("messages", []):
            total += 4 + self.estimate_content(m.get("content"), model)  # role overhead
        for tool in body.get("tools", []) or []:
            total += self.estimate_text(json.dumps(tool, sort_keys=True), model)
        return total

    def request_chars(self, body: dict[str, Any]) -> int:
        n = len(text_of(body.get("system")))
        for m in body.get("messages", []):
            n += len(text_of(m.get("content")))
        for tool in body.get("tools", []) or []:
            n += len(json.dumps(tool, sort_keys=True))
        return n

    def calibrate(self, model: str | None, chars_sent: int, prompt_tokens_billed: int) -> float:
        """Update the ratio from a real response. Returns the new ratio."""
        if chars_sent <= 0 or prompt_tokens_billed <= 0:
            return self.ratio(model)
        observed = min(_MAX_RATIO, max(_MIN_RATIO, chars_sent / prompt_tokens_billed))
        prev = self.chars_per_token.get(model or "")
        new = observed if prev is None else (1 - _EMA_ALPHA) * prev + _EMA_ALPHA * observed
        self.chars_per_token[model or ""] = new
        return new
