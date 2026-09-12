"""Relevance scoring: how much does the model still need this block?

Signals (all deterministic, no LLM call, sub-millisecond):
  recency     - position in the conversation (later = more relevant)
  forward_ref - identifiers in the block that are mentioned *after* it,
                weighted by rarity (an identifier that appears in 2 blocks is
                a real reference; one that appears in 40 is boilerplate).
                This is the question-aware idea from LongLLMLingua applied
                to a whole conversation instead of a single query.
  question    - rarity-weighted overlap with the latest user message
  working_set - the newest result for each file path is protected
  error       - error output is kept (it is what the model is fixing)
  duplicate   - an older read of a file that was read again later is nearly
                worthless (the newer copy supersedes it)
Score in [0, 1]; lower = elide first.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .model import Block, file_path_of


@dataclass
class Scored:
    block: Block
    score: float
    reasons: list[str]


def score_blocks(blocks: list[Block], last_user_idents: set[str]) -> list[Scored]:
    n_msgs = max((b.msg_index for b in blocks), default=0) + 1
    df: Counter[str] = Counter()
    for b in blocks:
        df.update(b.idents)

    # identifiers mentioned at or after each message index (suffix union)
    suffix: list[set[str]] = [set() for _ in range(n_msgs + 1)]
    for b in blocks:
        suffix[b.msg_index] |= b.idents
    for i in range(n_msgs - 1, -1, -1):
        suffix[i] |= suffix[i + 1]

    newest_for_path: dict[str, int] = {}
    for b in blocks:
        p = file_path_of(b.tool_input) if b.kind == "tool_result" else None
        if p:
            newest_for_path[p] = max(newest_for_path.get(p, -1), b.msg_index)

    def strength(idents: set[str]) -> float:
        # 1/(df-1): an identifier shared with exactly one other block counts 1.0
        return sum(1.0 / max(1, df[i] - 1) for i in idents)

    out: list[Scored] = []
    for b in blocks:
        reasons: list[str] = []
        recency = (b.msg_index + 1) / n_msgs
        later = suffix[b.msg_index + 1] if b.msg_index + 1 < len(suffix) else set()
        refs = b.idents & later
        ref_strength = strength(refs)
        q_strength = strength(b.idents & last_user_idents)
        score = 0.30 * recency + 0.45 * min(1.0, ref_strength / 2.0) + 0.25 * min(1.0, q_strength)
        if ref_strength >= 0.5:
            reasons.append(f"{len(refs)} identifier(s) referenced later (strength {ref_strength:.1f})")
        if q_strength >= 0.5:
            reasons.append("matches the latest user message")
        path = file_path_of(b.tool_input) if b.kind == "tool_result" else None
        if path and newest_for_path.get(path) == b.msg_index:
            score += 0.15
            reasons.append("newest read of " + path)
        elif path:
            score *= 0.3
            # its "forward references" are mostly its own newer copy - not a reason to keep it
            reasons = ["superseded by a later read of " + path]
        if b.is_error:
            score += 0.2
            reasons.append("error output")
        out.append(Scored(b, min(1.0, score), reasons))
    return out
