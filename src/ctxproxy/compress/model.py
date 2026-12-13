"""Normalized view of a Messages-API request for the compression engine.

Every elidable unit is a `Block` with a stable fingerprint (sha1 of role +
content), so the same block gets the same decision on every subsequent
request in the session. That determinism is what keeps the compressed
prompt prefix byte-identical between compaction events (prompt-cache safety).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterator

from ..tokens import text_of

_IDENT = re.compile(
    r"(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+"       # file paths
    r"|[A-Za-z_][A-Za-z0-9_]*(?:[A-Z][a-z0-9]+|_[a-z0-9]+)[A-Za-z0-9_]*"  # camel/snake identifiers
    r"|\b\d{3,}\b"                                 # numbers (ports, line numbers, ids)
    r"|\"[^\"\n]{3,60}\"|'[^'\n]{3,60}'"           # quoted literals
)
_ERROR = re.compile(r"\b(error|exception|traceback|failed|panic|fatal|warning)\b", re.I)
_STOPWORDS = {"the", "and", "for", "that", "this", "with", "from", "have", "will", "your"}


def identifiers(text: str) -> set[str]:
    out: set[str] = set()
    for m in _IDENT.finditer(text):
        tok = m.group(0).strip("\"'")
        if len(tok) >= 4 and tok.lower() not in _STOPWORDS:
            out.add(tok)
    return out


def fingerprint(role: str, content: Any) -> str:
    raw = json.dumps({"r": role, "c": content}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class Block:
    msg_index: int
    block_index: int | None      # None when message content is a plain string
    role: str                    # user | assistant
    kind: str                    # text | tool_use | tool_result | thinking | other
    content: Any                 # the raw block (dict) or string
    text: str
    fp: str
    tool_name: str | None = None
    tool_input: dict | None = None
    tool_use_id: str | None = None
    is_error: bool = False
    idents: set[str] = field(default_factory=set)

    @property
    def elidable(self) -> bool:
        # We never rewrite the human's own words, tool_use calls (the model
        # must see what it asked for), or thinking blocks (opaque).
        if self.kind == "tool_result":
            payload = self.content.get("content")
            # A text stub cannot faithfully represent images, documents or nested cache markers.
            return isinstance(payload, str) or (
                isinstance(payload, list) and all(
                    isinstance(item, dict) and item.get("type") == "text"
                    and set(item) <= {"type", "text"} for item in payload
                )
            )
        return (self.kind == "text" and self.role == "assistant"
                and isinstance(self.content, dict) and not self.content.get("citations"))


def iter_blocks(messages: list[dict[str, Any]]) -> Iterator[Block]:
    tool_names: dict[str, tuple[str, dict]] = {}
    for mi, msg in enumerate(messages):
        role = msg.get("role", "user")
        content = msg.get("content")
        if isinstance(content, str):
            yield Block(mi, None, role, "text", content, content, fingerprint(role, content), idents=identifiers(content))
            continue
        for bi, blk in enumerate(content or []):
            if not isinstance(blk, dict):
                continue
            kind = blk.get("type", "other")
            txt = text_of([blk])
            b = Block(mi, bi, role, kind, blk, txt, fingerprint(role, blk), idents=identifiers(txt))
            if kind == "tool_use":
                b.tool_name = blk.get("name")
                b.tool_input = blk.get("input") if isinstance(blk.get("input"), dict) else None
                b.tool_use_id = blk.get("id")
                if b.tool_use_id:
                    tool_names[b.tool_use_id] = (b.tool_name or "", b.tool_input or {})
            elif kind == "tool_result":
                b.tool_use_id = blk.get("tool_use_id")
                b.is_error = bool(blk.get("is_error")) or bool(_ERROR.search(txt[:2000]))
                if b.tool_use_id in tool_names:
                    b.tool_name, b.tool_input = tool_names[b.tool_use_id]
            yield b


def file_path_of(tool_input: dict | None) -> str | None:
    if not tool_input:
        return None
    for key in ("file_path", "path", "notebook_path", "filename"):
        v = tool_input.get(key)
        if isinstance(v, str):
            return v
    return None
