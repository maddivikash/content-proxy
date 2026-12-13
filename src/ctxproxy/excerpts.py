"""Bounded, process-local excerpts for stdio clients. No file or network access."""
from __future__ import annotations

import heapq
import re
import secrets
import threading
from collections import OrderedDict

MAX_CHARS = 1_000_000
_cache: OrderedDict[str, str] = OrderedDict()
_lock = threading.Lock()
_words = re.compile(r"[\w.-]+")
_signal = re.compile(r"\b(?:error|failed|exception|fatal|traceback|panic|warning)\b", re.I)


def _excerpt(text: str, query: str, budget: int) -> str:
    if len(text) <= budget:
        return text
    # Split long lines too, so a minified log cannot consume the entire budget.
    width = min(400, budget // 3)
    terms = set(_words.findall(query.casefold()))
    chunks = []
    for line in text.splitlines(keepends=True):
        if chunks and len(chunks[-1]) + len(line) <= width:
            chunks[-1] += line
        else:
            chunks.extend(line[i:i + width] for i in range(0, len(line), width))

    def priority(i: int) -> tuple[int, bool, bool, int]:
        part = chunks[i]
        hits = len(terms.intersection(_words.findall(part.casefold()))) if terms else 0
        return hits, bool(_signal.search(part)), i in (0, len(chunks) - 1), i

    # Reserve space for a gap marker between any two selected chunks.
    gap = "\n[…]\n"
    remaining = budget
    selected = []
    for i in heapq.nlargest(budget // width + 3, range(len(chunks)), key=priority):
        cost = len(chunks[i]) + len(gap)
        if cost <= remaining:
            selected.append(i)
            remaining -= cost
    parts = []
    last = -1
    for i in sorted(selected):
        if i != last + 1:
            parts.append(gap)
        parts.append(chunks[i])
        last = i
    if last < len(chunks) - 1:
        parts.append(gap)
    return "".join(parts)[:budget]


def compress_context(text: str, query: str = "", max_chars: int = 4000) -> dict:
    """Extract relevant text from supplied logs or code. Prefer query terms and errors.
    Returns an excerpt and a temporary ref for recall_excerpt in this process.
    Input up to 1M characters, excerpt budget 256–32000. No files are read.
    """
    if not text or len(text) > MAX_CHARS or len(query) > 1000 or not 256 <= max_chars <= 32000:
        raise ValueError("Use 1–1000000 input characters, query up to 1000 and max_chars 256–32000")
    excerpt = _excerpt(text, query, max_chars)
    ref = "local-" + secrets.token_hex(12)
    with _lock:
        _cache[ref] = text
        while len(_cache) > 32 or sum(map(len, _cache.values())) > 4 * MAX_CHARS:
            _cache.popitem(last=False)
    return {"ref": ref, "excerpt": excerpt, "original_chars": len(text),
            "excerpt_chars": len(excerpt), "truncated": len(text) > max_chars}


def recall_excerpt(ref: str, offset: int = 0, limit: int = 4000) -> dict:
    """Read original text stored by compress_context. Follow next_offset until null.
    Refs expire on eviction or server exit. Offsets count characters, starting at zero.
    """
    with _lock:
        text = _cache.get(ref)
    if text is None:
        raise ValueError("Unknown or expired local reference. Submit the original text again.")
    if not 0 <= offset <= len(text) or not 1 <= limit <= 32000:
        raise ValueError("Use a valid character offset and limit 1–32000")
    end = min(offset + limit, len(text))
    return {"ref": ref, "text": text[offset:end], "next_offset": end if end < len(text) else None}
