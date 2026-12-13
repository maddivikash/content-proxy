"""Cache-aware compression engine.

Algorithm per request:
  1. Estimate prompt tokens.
  2. Re-apply the session's *frozen* elision set (same block -> same stub).
  3. If still above HIGH_WATER: pick more blocks (policy) to get below
     LOW_WATER. This is a "compaction event" - it changes the prompt prefix
     once and pays one cache write; afterwards the prefix is frozen again.
  4. Replace each elided block with a short stub that says what was removed,
     how big it was, keeps a few salient lines, and names a ref id the model
     can pass to the MCP `recall_context` tool. Nothing is lost for good.

Structural invariants: tool_use/tool_result pairing is untouched (we only
replace the *content* of a tool_result), user text is never rewritten,
message count and roles are unchanged, cache_control markers are preserved.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from ..tokens import TokenEstimator, text_of
from .model import Block, file_path_of, identifiers, iter_blocks
from .policies import Candidate, Policy, build_candidates, get_policy

_SALIENT = re.compile(r"\b(error|exception|traceback|failed|warning|todo|fixme)\b", re.I)


@dataclass
class Elision:
    ref: str
    fp: str
    kind: str
    tool_name: str | None
    path: str | None
    est_tokens: int
    chars: int
    stub: str
    reasons: list[str]
    score: float
    original: Any                      # original block content (for recall)
    idents: set[str] = field(default_factory=set)
    created_at: float = field(default_factory=time.time)

    def public(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        d.pop("original", None)
        d.pop("idents", None)
        return d


@dataclass
class SessionState:
    session_id: str
    policy_name: str
    elisions: dict[str, Elision] = field(default_factory=dict)   # fp -> Elision
    by_ref: dict[str, Elision] = field(default_factory=dict)
    compactions: int = 0
    injections: dict[str, list[str]] = field(default_factory=dict)   # user-msg fp -> restored refs
    restores: int = 0
    # prefix tracking is per *conversation* within a session: Claude Code sends
    # side requests (title generation, subagents) under the same session id,
    # and comparing those against the main loop would look like history rewrites.
    last_original_fps: dict[str, list[str]] = field(default_factory=dict)
    last_compressed_fps: dict[str, list[str]] = field(default_factory=dict)
    last_explanation: dict[str, Any] = field(default_factory=dict)


@dataclass
class CompressionResult:
    body: dict[str, Any]
    est_before: int
    est_after: int
    chars_before: int
    chars_after: int
    applied: list[Elision]           # every elision present in this request
    new: list[Elision]               # elisions decided on this request
    compaction_event: bool
    restored: list[Elision]          # elisions re-injected because the latest user message needs them
    prefix_stable: bool | None       # vs. previous compressed request (None on first)
    client_prefix_stable: bool | None
    elapsed_ms: float

    @property
    def tokens_removed(self) -> int:
        return max(0, self.est_before - self.est_after)

    @property
    def chars_removed(self) -> int:
        return max(0, self.chars_before - self.chars_after)


class CompressionEngine:
    def __init__(
        self,
        estimator: TokenEstimator,
        policy: str | Policy = "relevance",
        high_water: int = 60_000,
        low_water: int = 40_000,
        keep_tail: int = 8,
        max_restores: int = 2,
        exclude_tools: frozenset[str] = frozenset(),
    ) -> None:
        self.estimator = estimator
        self.policy: Policy = get_policy(policy) if isinstance(policy, str) else policy
        self.high_water = high_water
        self.low_water = low_water
        self.keep_tail = keep_tail
        self.max_restores = max_restores
        self.exclude_tools = exclude_tools
        self.sessions: dict[str, SessionState] = {}

    # ------------------------------------------------------------------ public
    def state(self, session_id: str) -> SessionState:
        st = self.sessions.get(session_id)
        if st is None:
            st = self.sessions[session_id] = SessionState(session_id, self.policy.name)
        return st

    def compress(self, session_id: str, body: dict[str, Any]) -> CompressionResult:
        t0 = time.perf_counter()
        st = self.state(session_id)
        model = body.get("model")
        messages: list[dict[str, Any]] = body.get("messages") or []
        est_before = self.estimator.estimate_request(body)
        chars_before = self.estimator.request_chars(body)

        blocks = list(iter_blocks(messages))
        original_fps = [_msg_fp(m) for m in messages]

        # 1) frozen elisions (same block -> same stub, so the prefix is stable)
        protected = self._protected(blocks, len(messages))
        applied = [st.elisions[b.fp] for b in blocks if b.fp in st.elisions and b.fp not in protected]
        est_stable = est_before - sum(e.est_tokens for e in applied)

        # 2) compaction event: recompute the *whole* elision set with hindsight.
        # A compaction breaks the prefix anyway, so re-evaluating every block
        # is free cache-wise - and it lets a block that turned out to matter
        # (referenced by a later message) come back in place.
        new: list[Elision] = []
        compaction = False
        if est_stable > self.high_water and messages:
            to_free = est_before - self.low_water
            last_user = _last_user_text(messages)
            cands = build_candidates(
                blocks, identifiers(last_user), protected,
                lambda s: self.estimator.estimate_text(s, model),
            )
            chosen: list[Elision] = []
            for c in self.policy.choose(cands, to_free):
                e = st.elisions.get(c.block.fp)
                if e is None:
                    e = self._make_elision(st, c, model)
                    if e.est_tokens <= 0:
                        continue
                    st.by_ref[e.ref] = e
                    new.append(e)
                else:
                    e.reasons, e.score = c.reasons, c.score
                chosen.append(e)
            compaction = {e.fp for e in chosen} != {e.fp for e in applied}
            if compaction:
                st.compactions += 1
            st.elisions = {e.fp: e for e in chosen}
            applied = chosen

        # 2b) question-aware restoration: if the newest user message names
        # something that lives in an elided block, put that block back - as an
        # addendum to that message (the tail), so the cached prefix is untouched.
        # The decision is frozen per user message, so later turns replay it.
        restored: list[Elision] = []
        injections: dict[str, list[Elision]] = {}
        by_ref_applied = {e.ref: e for e in applied}
        if applied:
            last_i = len(messages) - 1
            for mi, msg in enumerate(messages):
                if msg.get("role") != "user":
                    continue
                key = f"{mi}:{_msg_fp(msg)}"      # position + content: identical questions at
                stored = st.injections.get(key)    # different turns are different decisions
                resolved = [by_ref_applied[r] for r in stored if r in by_ref_applied] if stored else []
                if resolved:
                    injections[key] = resolved
                elif mi == last_i:
                    q = _user_text_only(msg)
                    if q:
                        already = {e.ref for lst in injections.values() for e in lst}
                        picks = self._pick_restores(q, [e for e in applied if e.ref not in already])
                        if picks:
                            st.injections[key] = [e.ref for e in picks]
                            injections[key] = picks
                            restored = picks
                            st.restores += len(picks)

        # 3) rewrite
        new_body = body if not applied else self._rewrite(body, {e.fp: e for e in applied}, injections)
        est_after = self.estimator.estimate_request(new_body) if applied else est_before
        chars_after = self.estimator.request_chars(new_body) if applied else chars_before

        compressed_fps = [_msg_fp(m) for m in new_body.get("messages") or []]
        conv = _conversation_key(body, original_fps)
        prev_c, prev_o = st.last_compressed_fps.get(conv), st.last_original_fps.get(conv)
        prefix_stable = _is_prefix(prev_c, compressed_fps) if prev_c else None
        client_stable = _is_prefix(prev_o, original_fps) if prev_o else None
        st.last_original_fps[conv], st.last_compressed_fps[conv] = original_fps, compressed_fps

        res = CompressionResult(
            new_body, est_before, est_after, chars_before, chars_after, applied, new,
            compaction, restored, prefix_stable, client_stable, (time.perf_counter() - t0) * 1000,
        )
        st.last_explanation = {
            "policy": self.policy.name,
            "est_before": est_before,
            "est_after": est_after,
            "compaction_event": compaction,
            "new_elisions": [e.public() for e in new],
            "restored": [e.public() for e in restored],
            "active_elisions": len(applied),
            "prefix_stable": prefix_stable,
            "client_prefix_stable": client_stable,
        }
        return res

    def recall(self, session_id: str, ref: str) -> Elision | None:
        st = self.sessions.get(session_id)
        return st.by_ref.get(ref) if st else None

    # ----------------------------------------------------------------- helpers
    def _protected(self, blocks: list[Block], n_msgs: int) -> set[str]:
        tail_start = max(0, n_msgs - self.keep_tail)
        prot: set[str] = set()
        for b in blocks:
            if b.msg_index >= tail_start or b.tool_name in self.exclude_tools:
                prot.add(b.fp)
            elif b.is_error and b.msg_index >= n_msgs - 3 * self.keep_tail:
                prot.add(b.fp)   # recent errors: the model is probably still fixing them
        return prot

    def _make_elision(self, st: SessionState, c: Candidate, model: str | None) -> Elision:
        b = c.block
        # Stable across restarts, distinct across sessions even for identical histories.
        key = json.dumps([st.session_id, b.fp]).encode()
        ref = "r" + hashlib.blake2s(key, digest_size=12).hexdigest()
        path = file_path_of(b.tool_input)
        stub = _stub(ref, b, c.est_tokens, path)
        return Elision(
            ref=ref, fp=b.fp, kind=b.kind, tool_name=b.tool_name, path=path,
            est_tokens=c.est_tokens - self.estimator.estimate_text(stub, model),
            chars=len(b.text), stub=stub, reasons=c.reasons, score=c.score,
            original=b.content, idents=b.idents,
        )

    def _pick_restores(self, question: str, applied: list[Elision]) -> list[Elision]:
        q = {i for i in identifiers(question) if len(i) >= 6}
        if not q:
            return []
        scored: list[tuple[int, Elision]] = []
        for e in applied:
            hits = q & e.idents
            if e.path and e.path in question:
                hits = hits | {e.path}
            if hits:
                scored.append((len(hits), e))
        scored.sort(key=lambda t: (-t[0], -t[1].created_at))
        return [e for _, e in scored[: self.max_restores]]

    def _rewrite(self, body: dict[str, Any], by_fp: dict[str, Elision],
                 injections: dict[str, list[Elision]] | None = None) -> dict[str, Any]:
        injections = injections or {}
        out = copy.copy(body)
        out["messages"] = new_msgs = []
        for mi, msg in enumerate(body.get("messages") or []):
            content = msg.get("content")
            inj = injections.get(f"{mi}:{_msg_fp(msg)}") if msg.get("role") == "user" else None
            if isinstance(content, str):
                if inj:
                    m2 = dict(msg)
                    m2["content"] = [{"type": "text", "text": content}] + [_restore_block(e) for e in inj]
                    new_msgs.append(m2)
                else:
                    new_msgs.append(msg)
                continue
            changed = False
            blocks_out: list[Any] = []
            for blk in content or []:
                if not isinstance(blk, dict):
                    blocks_out.append(blk)
                    continue
                fp = _block_fp(msg.get("role", "user"), blk)
                e = by_fp.get(fp)
                if e is None:
                    blocks_out.append(blk)
                    continue
                changed = True
                nb = dict(blk)
                if blk.get("type") == "tool_result":
                    nb["content"] = e.stub
                elif blk.get("type") == "text":
                    nb["text"] = e.stub
                blocks_out.append(nb)
            if inj:
                blocks_out += [_restore_block(e) for e in inj]
                changed = True
            if changed:
                m2 = dict(msg)
                m2["content"] = blocks_out
                new_msgs.append(m2)
            else:
                new_msgs.append(msg)
        return out


# ---------------------------------------------------------------- module utils
def _msg_fp(m: dict[str, Any]) -> str:
    from .model import fingerprint
    return fingerprint(m.get("role", "user"), m.get("content"))


def _block_fp(role: str, blk: dict[str, Any]) -> str:
    from .model import fingerprint
    return fingerprint(role, blk)


def _conversation_key(body: dict[str, Any], original_fps: list[str]) -> str:
    """Same system prompt + same opening message = same conversation thread."""
    sys_text = text_of(body.get("system"))
    head = original_fps[0] if original_fps else ""
    return hashlib.sha1((sys_text[:4000] + "|" + head).encode("utf-8")).hexdigest()[:12]


def _is_prefix(prev: list[str], cur: list[str]) -> bool:
    return len(cur) >= len(prev) and cur[: len(prev)] == prev


def _user_text_only(msg: dict[str, Any]) -> str:
    """Text the human typed in this user message (ignores tool_result blocks)."""
    c = msg.get("content")
    if isinstance(c, str):
        return c
    return "\n".join(b.get("text", "") for b in c or [] if isinstance(b, dict) and b.get("type") == "text")


def _restore_block(e: Elision) -> dict[str, Any]:
    original = e.original
    if isinstance(original, dict):
        original = original.get("content") if original.get("type") == "tool_result" else original.get("text", "")
    if not isinstance(original, str):
        original = text_of(original)
    what = f"{e.tool_name or e.kind} {e.path or ''}".strip()
    return {"type": "text", "text": f"[ctxproxy restored {e.ref} ({what}) because this message refers to it]\n{original}"}


def _last_user_text(messages: list[dict[str, Any]]) -> str:
    for m in reversed(messages):
        if m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, str):
            return c
        texts = [b.get("text", "") for b in c or [] if isinstance(b, dict) and b.get("type") == "text"]
        if texts:
            return "\n".join(texts)
    return ""


def _stub(ref: str, b: Block, est_tokens: int, path: str | None) -> str:
    lines = [ln for ln in b.text.splitlines() if ln.strip()]
    keep: list[str] = lines[:2]
    salient = [ln for ln in lines[2:-1] if _SALIENT.search(ln)][:3]
    keep += salient
    if len(lines) > 2:
        keep.append(lines[-1])
    preview = "\n".join(ln[:160] for ln in keep)
    what = b.tool_name or ("assistant message" if b.role == "assistant" else b.kind)
    if path:
        what += f" {path}"
    if b.tool_input and not path:
        what += " " + json.dumps(b.tool_input, sort_keys=True)[:120]
    return (
        f"[ctxproxy elided {ref}: {what}, ~{est_tokens:,} tokens, {len(lines)} lines. "
        f"If you need the full content call the MCP tool recall_context(\"{ref}\").]\n"
        f"{preview}"
    )
