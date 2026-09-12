"""A fake Anthropic Messages API for tests and offline demos.

Bills tokens at exactly 3.6 chars/token and simulates prefix caching: the
longest previously seen message-prefix (by content hash) is returned as
cache_read_input_tokens, the remainder as cache_creation_input_tokens. That is
enough to demonstrate - and test - that the proxy keeps the prefix stable.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from .tokens import text_of

CHARS_PER_TOKEN = 3.6


def _tokens(s: str) -> int:
    return max(1, math.ceil(len(s) / CHARS_PER_TOKEN)) if s else 0


def _prefix_hashes(body: dict[str, Any]) -> list[str]:
    h = hashlib.sha1(json.dumps(body.get("system"), sort_keys=True, default=str).encode()).hexdigest()
    out = []
    for m in body.get("messages", []):
        h = hashlib.sha1((h + json.dumps(m, sort_keys=True, default=str)).encode()).hexdigest()
        out.append(h)
    return out


class MockUpstream:
    def __init__(self) -> None:
        self.seen: dict[str, int] = {}       # prefix hash -> cumulative tokens up to that message
        self.requests: list[dict[str, Any]] = []
        self.app = Starlette(routes=[
            Route("/v1/messages", self.messages, methods=["POST"]),
            Route("/v1/messages/count_tokens", self.count_tokens, methods=["POST"]),
        ])

    def _usage(self, body: dict[str, Any]) -> dict[str, int]:
        hashes = _prefix_hashes(body)
        running = _tokens(text_of(body.get("system")))
        cache_read = 0
        cumulative: list[int] = []
        for m, h in zip(body.get("messages", []), hashes):
            running += 4 + _tokens(text_of(m.get("content")))
            cumulative.append(running)
        # longest cached prefix, excluding the final message (the new turn)
        for i in range(len(hashes) - 2, -1, -1):
            if hashes[i] in self.seen:
                cache_read = self.seen[hashes[i]]
                break
        for h, c in zip(hashes, cumulative):
            self.seen[h] = c
        total = running
        return {"input_tokens": 0, "cache_read_input_tokens": cache_read,
                "cache_creation_input_tokens": total - cache_read, "output_tokens": 12}

    async def count_tokens(self, request: Request) -> JSONResponse:
        body = await request.json()
        n = _tokens(text_of(body.get("system")))
        for m in body.get("messages", []):
            n += 4 + _tokens(text_of(m.get("content")))
        return JSONResponse({"input_tokens": n})

    async def messages(self, request: Request) -> Any:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"type": "error", "error": {"type": "invalid_request_error", "message": "bad json"}}, status_code=400)
        self.requests.append(body)
        usage = self._usage(body)
        text = "ok"
        if not body.get("stream"):
            return JSONResponse({
                "id": "msg_mock", "type": "message", "role": "assistant", "model": body.get("model"),
                "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "usage": usage,
            })

        async def sse():
            start_usage = {**usage, "output_tokens": 1}
            yield _ev("message_start", {"message": {"id": "msg_mock", "type": "message", "role": "assistant",
                                                    "model": body.get("model"), "content": [], "usage": start_usage}})
            yield _ev("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}})
            yield _ev("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": text}})
            yield _ev("content_block_stop", {"index": 0})
            yield _ev("message_delta", {"delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": usage["output_tokens"]}})
            yield _ev("message_stop", {})

        return StreamingResponse(sse(), media_type="text/event-stream")


def _ev(t: str, payload: dict[str, Any]) -> bytes:
    return f"event: {t}\ndata: {json.dumps({'type': t, **payload})}\n\n".encode()


def create_app() -> Starlette:
    return MockUpstream().app
