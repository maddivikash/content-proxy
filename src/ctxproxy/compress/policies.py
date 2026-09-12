"""Compression policies. Each returns the blocks to elide, in order.

  passthrough - baseline, never elides (so the harness has a control)
  mask        - observation masking: elide the *oldest* tool results first,
                ignoring content (the strong, cheap baseline from the
                long-horizon-agent literature)
  relevance   - elide the *least relevant* blocks first using
                relevance.score_blocks (recency + forward references +
                working-set + error + duplicate signals)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol

from .model import Block
from .relevance import Scored, score_blocks


@dataclass
class Candidate:
    block: Block
    est_tokens: int
    score: float
    reasons: list[str]


class Policy(Protocol):
    name: str

    def choose(self, candidates: list[Candidate], tokens_to_free: int) -> list[Candidate]: ...


class Passthrough:
    name = "passthrough"

    def choose(self, candidates: list[Candidate], tokens_to_free: int) -> list[Candidate]:
        return []


def _take_until(ordered: list[Candidate], tokens_to_free: int) -> list[Candidate]:
    chosen: list[Candidate] = []
    freed = 0
    for c in ordered:
        if freed >= tokens_to_free:
            break
        chosen.append(c)
        freed += c.est_tokens
    return chosen


class ObservationMasking:
    name = "mask"

    def choose(self, candidates: list[Candidate], tokens_to_free: int) -> list[Candidate]:
        tool_results = [c for c in candidates if c.block.kind == "tool_result"]
        tool_results.sort(key=lambda c: (c.block.msg_index, c.block.block_index or 0))
        return _take_until(tool_results, tokens_to_free)


class Relevance:
    name = "relevance"

    def choose(self, candidates: list[Candidate], tokens_to_free: int) -> list[Candidate]:
        # Lowest score first; break ties by size (bigger frees more per bust).
        ordered = sorted(candidates, key=lambda c: (c.score, -c.est_tokens))
        return _take_until(ordered, tokens_to_free)


POLICIES: dict[str, Callable[[], Policy]] = {
    "passthrough": Passthrough,
    "mask": ObservationMasking,
    "relevance": Relevance,
}


def get_policy(name: str) -> Policy:
    try:
        return POLICIES[name]()
    except KeyError:
        raise ValueError(f"unknown policy {name!r}; choose from {sorted(POLICIES)}") from None


def build_candidates(
    blocks: list[Block],
    last_user_idents: set[str],
    protected: set[str],
    est_tokens: Callable[[str], int],
    min_tokens: int = 60,
) -> list[Candidate]:
    scored: dict[str, Scored] = {s.block.fp: s for s in score_blocks(blocks, last_user_idents)}
    out: list[Candidate] = []
    for b in blocks:
        if not b.elidable or b.fp in protected:
            continue
        t = est_tokens(b.text)
        if t < min_tokens:
            continue
        s = scored[b.fp]
        out.append(Candidate(b, t, s.score, s.reasons))
    return out
