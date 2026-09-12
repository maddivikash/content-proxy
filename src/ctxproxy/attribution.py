"""Human-readable session labels.

Claude Code keeps a transcript per session at
~/.claude/projects/<cwd-slug>/<session-id>.jsonl whose `user` entries carry the
working directory and the prompt the person typed. When the proxy runs on the
same machine (the normal case) that is the most reliable source for "which
project, what were they doing". Falls back to parsing the request itself.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from .tokens import text_of

_CWD_RE = re.compile(r"(?:Primary working directory|Working directory|cwd)\s*[:=]\s*([^\s`'\"]+)", re.I)
_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_cache: dict[str, tuple[float, str | None, str | None]] = {}
_RETRY_SECONDS = 20.0


def claude_projects_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR", "~/.claude")).expanduser() / "projects"


def from_transcript(session_id: str) -> tuple[str | None, str | None]:
    """(cwd, first prompt) from Claude Code's transcript, or (None, None)."""
    try:
        matches = list(claude_projects_dir().glob(f"*/{session_id}.jsonl"))
    except OSError:
        return None, None
    if not matches:
        return None, None
    cwd = prompt = None
    try:
        with matches[0].open("r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i > 400 or (cwd and prompt):
                    break
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("type") != "user":
                    continue
                cwd = cwd or d.get("cwd")
                if prompt is None:
                    prompt = _clean_prompt(((d.get("message") or {}).get("content")))
    except OSError:
        return cwd, prompt
    return cwd, prompt


def _clean_prompt(content: Any) -> str | None:
    if content is None:
        return None
    texts = [content] if isinstance(content, str) else [
        b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
    for t in texts:
        t = re.sub(r"\s+", " ", _REMINDER_RE.sub("", t)).strip()
        if t and not t.startswith("<") and not t.startswith("[Request interrupted") and not t.startswith("Caveat:"):
            return t[:90]
    return None


def from_request(body: dict[str, Any]) -> tuple[str | None, str | None]:
    """Best effort from the request: a cwd line in the system prompt + first user text."""
    cwd = None
    m = _CWD_RE.search(text_of(body.get("system")))
    if m:
        cwd = m.group(1)
    title = None
    for msg in body.get("messages", []):
        if msg.get("role") == "user":
            title = _clean_prompt(msg.get("content"))
            if title:
                break
    return cwd, title


def labels(session_id: str, body: dict[str, Any]) -> tuple[str | None, str | None]:
    """(project, title). Project is the basename of the working directory."""
    now = time.time()
    hit = _cache.get(session_id)
    if hit and (hit[1] or now - hit[0] < _RETRY_SECONDS):
        cwd, title = hit[1], hit[2]
    else:
        cwd, title = from_transcript(session_id)
        _cache[session_id] = (now, cwd, title)
    if not cwd or not title:
        rc, rt = from_request(body)
        cwd, title = cwd or rc, title or rt
    project = (cwd.rstrip("/").rsplit("/", 1)[-1] or cwd) if cwd else None
    return project, title
