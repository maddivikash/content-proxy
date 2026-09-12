"""Builders for synthetic conversations used across tests."""
from __future__ import annotations

from typing import Any


def read_turn(tid: int, path: str, content: str) -> list[dict[str, Any]]:
    return [
        {"role": "assistant", "content": [
            {"type": "text", "text": f"Reading {path}"},
            {"type": "tool_use", "id": f"toolu_{tid}", "name": "Read", "input": {"file_path": path}},
        ]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"toolu_{tid}", "content": content}]},
    ]


def big_file(path: str, seed: int, lines: int = 120, needle: str | None = None) -> str:
    out = [f"# {path}"] + [f"value_{seed}_{i} = compute_{seed}({i} * {seed})" for i in range(lines)]
    if needle:
        out.insert(lines // 2, needle)
    return "\n".join(out)


def conversation(n_reads: int, needle_at: int | None = None, needle: str = "SECRET_LIMIT_77 = 4242",
                 start: int = 0) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = [{"role": "user", "content": "Fix the failing tests."}]
    for i in range(start, start + n_reads):
        path = f"src/mod_{i}.py"
        msgs += read_turn(i + 1, path, big_file(path, i, needle=needle if i == needle_at else None))
        msgs.append({"role": "assistant", "content": [{"type": "text", "text": f"Done with {path}."}]})
        msgs.append({"role": "user", "content": f"continue {i}"})
    return msgs


def body(messages: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"model": "claude-sonnet-5", "max_tokens": 512, "system": "You are a coding agent.",
            "messages": messages, **extra}
