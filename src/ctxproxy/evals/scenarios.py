"""Synthetic agentic-coding sessions with planted facts ("needles").

A scenario is a deterministic (seeded) transcript in Anthropic Messages format
in which the agent reads many files via tool calls. Some files contain needles -
specific facts (a port, a constant, an error string) - and later user turns
reference some of them. The harness then checks which needles survive
compression *when they are still needed*, and which distractors were removed.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

WORDS = ("config", "handler", "router", "schema", "client", "worker", "queue", "cache", "token", "session",
         "parser", "buffer", "socket", "metrics", "payload", "cursor", "policy", "ledger", "engine", "stream")


@dataclass
class Needle:
    key: str            # what the user will later ask about, e.g. "DB_PORT"
    value: str          # the literal that must survive, e.g. "5433"
    path: str
    asked_at_turn: int | None = None   # None = distractor (never asked)


@dataclass
class Scenario:
    name: str
    messages: list[dict[str, Any]]
    system: str
    needles: list[Needle]
    turn_boundaries: list[int] = field(default_factory=list)   # message index after each user turn

    def requests(self) -> list[dict[str, Any]]:
        """The sequence of API request bodies an agent would send (one per turn)."""
        out = []
        for end in self.turn_boundaries:
            out.append({"model": "claude-sonnet-5", "max_tokens": 1024, "system": self.system,
                        "messages": self.messages[:end]})
        return out


def _code_lines(rng: random.Random, n: int, path: str) -> list[str]:
    lines = [f"# {path}", "from __future__ import annotations", ""]
    for i in range(n):
        a, b = rng.choice(WORDS), rng.choice(WORDS)
        lines.append(rng.choice([
            f"def {a}_{b}_{i}(x: int) -> int:", f"    return {a}({b}(x) + {rng.randint(1, 99)})",
            f"{a.upper()}_{b.upper()} = {rng.randint(100, 9999)}", f"    self.{a} = {b}Client(timeout={rng.randint(1, 60)})",
            f"    logger.debug('{a} {b} %s', {b})", "", f"class {a.title()}{b.title()}:",
        ]))
    return lines


def build(name: str, seed: int, turns: int, files: int, needles_asked: int, distractors: int,
          lines_per_file: int = 120, edit_prob: float = 0.35, repeat_asks: int = 0) -> Scenario:
    rng = random.Random(seed)
    system = "You are a coding agent working in a Python repository. Use tools to read files before editing."
    paths = [f"src/pkg/{rng.choice(WORDS)}_{i}.py" for i in range(files)]
    needles: list[Needle] = []
    file_text: dict[str, str] = {}
    for i, p in enumerate(paths):
        lines = _code_lines(rng, lines_per_file, p)
        if i < needles_asked + distractors:
            key = f"{rng.choice(WORDS).upper()}_LIMIT_{i}"
            val = str(rng.randint(1000, 99999))
            lines.insert(rng.randint(5, len(lines) - 5), f"{key} = {val}  # tuned in prod")
            needles.append(Needle(key, val, p))
        file_text[p] = "\n".join(lines)

    # Plan the reads first so questions only ever refer to files already read.
    reads: list[list[str]] = []
    for t in range(turns):
        reads.append([paths[(t * 2 + k) % len(paths)] if t * 2 + k < files else rng.choice(paths)
                      for k in range(rng.randint(1, 2))])
    first_read = {}
    for t, ps in enumerate(reads):
        for p in ps:
            first_read.setdefault(p, t)
    asks: dict[int, Needle] = {}
    for nd in needles[:needles_asked]:
        fr = first_read.get(nd.path)
        if fr is None:
            continue
        options = [t for t in range(fr + 3, turns) if t not in asks]
        if options:
            t = rng.choice(options)
            asks[t] = nd
            nd.asked_at_turn = t
    # repeat asks: the same fact is needed again later (rewards policies that
    # notice the earlier reference and keep the block instead of re-restoring)
    for nd in [n for n in needles if n.asked_at_turn is not None][:repeat_asks]:
        options = [t for t in range(nd.asked_at_turn + 4, turns) if t not in asks]
        if options:
            asks[rng.choice(options)] = nd

    msgs: list[dict[str, Any]] = []
    boundaries: list[int] = []
    tid = 0
    msgs.append({"role": "user", "content": "Please review the package and fix the failing tests."})
    for t in range(turns):
        for p in reads[t]:
            tid += 1
            msgs.append({"role": "assistant", "content": [
                {"type": "text", "text": f"Let me look at {p}."},
                {"type": "tool_use", "id": f"toolu_{tid}", "name": "Read", "input": {"file_path": p}},
            ]})
            msgs.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": f"toolu_{tid}", "content": file_text[p]},
            ]})
            if rng.random() < edit_prob:
                # an edit that quotes a line from the file: a forward reference to that read
                line = rng.choice([ln for ln in file_text[p].splitlines() if "=" in ln] or ["pass"])
                tid += 1
                msgs.append({"role": "assistant", "content": [
                    {"type": "tool_use", "id": f"toolu_{tid}", "name": "Edit",
                     "input": {"file_path": p, "old_string": line, "new_string": line + "  # reviewed"}},
                ]})
                msgs.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": f"toolu_{tid}", "content": f"The file {p} has been updated."},
                ]})
        boundaries.append(len(msgs))
        if t in asks:
            nd = asks[t]
            msgs.append({"role": "assistant", "content": [{"type": "text", "text": "I have a picture of the module now."}]})
            msgs.append({"role": "user", "content": f"What value is {nd.key} set to in {nd.path}? Keep it as is when you refactor."})
            boundaries.append(len(msgs))
        else:
            msgs.append({"role": "assistant", "content": [{"type": "text", "text": f"Noted. Continuing with turn {t}."}]})
            msgs.append({"role": "user", "content": f"Go on ({t})."})
            boundaries.append(len(msgs))
    return Scenario(name, msgs, system, needles, boundaries)


SCENARIOS = {
    "small": lambda: build("small", seed=1, turns=14, files=10, needles_asked=3, distractors=3, lines_per_file=80),
    "medium": lambda: build("medium", seed=2, turns=30, files=18, needles_asked=5, distractors=6),
    "rereads": lambda: build("rereads", seed=3, turns=30, files=6, needles_asked=3, distractors=2, lines_per_file=150),
    "long": lambda: build("long", seed=4, turns=60, files=30, needles_asked=8, distractors=10),
    "repeat-ask": lambda: build("repeat-ask", seed=5, turns=40, files=20, needles_asked=6, distractors=6, repeat_asks=4),
}
