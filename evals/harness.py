"""Evaluation harness - written before the compression engine on purpose.

Context compression fails silently: the model's output still reads fluently
after something important was dropped. So every policy is measured, per
scenario, on the same axes:

  compression   tokens after / before on the final request (lower = smaller)
  needle_recall fraction of needles still *needed* (asked about at or after
                the current turn) that are present verbatim in the compressed
                request at the turn they are asked   (higher = better)
  distractor    fraction of never-asked needle files whose content was elided
                by the end (higher = the policy removes the right things)
  cache_busts   number of turns where the compressed prefix differed from the
                previous turn's (each one is a prompt-cache miss we caused)
  compactions   number of compaction events
  valid         structural validity: tool_use/tool_result pairing, roles,
                message count all unchanged
  ms/turn       compression latency

Optional --judge: send each ask-turn through a real model with the compressed
context and grade whether the answer contains the needle value.
"""
from __future__ import annotations

import json
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rich.console import Console  # noqa: E402
from rich.table import Table  # noqa: E402

from ctxproxy.compress import CompressionEngine  # noqa: E402
from ctxproxy.compress.policies import POLICIES  # noqa: E402
from ctxproxy.tokens import TokenEstimator, text_of  # noqa: E402

from .scenarios import SCENARIOS, Scenario  # noqa: E402


@dataclass
class Result:
    scenario: str
    policy: str
    est_before: int
    est_after: int
    compression: float
    needle_recall: float
    needle_kept: float          # present without needing restoration
    needles_checked: int
    distractor_elided: float
    cache_busts: int
    compactions: int
    restores: int
    valid: bool
    ms_per_turn: float
    judge_accuracy: float | None = None


def structurally_valid(orig: list[dict[str, Any]], comp: list[dict[str, Any]]) -> bool:
    if len(orig) != len(comp):
        return False
    for a, b in zip(orig, comp):
        if a.get("role") != b.get("role"):
            return False
        if isinstance(a.get("content"), str):
            if isinstance(b.get("content"), str):
                if a["content"] != b["content"]:
                    return False
                continue
            # str -> [text(original), restored...] promotion is allowed
            if not (b["content"] and b["content"][0].get("text") == a["content"] and _only_restores(b["content"][1:])):
                return False
            continue
        if isinstance(a.get("content"), list):
            if len(b["content"]) < len(a["content"]) or not _only_restores(b["content"][len(a["content"]):]):
                return False
            for x, y in zip(a["content"], b["content"]):
                if x.get("type") != y.get("type") or x.get("tool_use_id") != y.get("tool_use_id") or x.get("id") != y.get("id"):
                    return False
                if x.get("type") == "tool_use" and x.get("input") != y.get("input"):
                    return False
                if a.get("role") == "user" and x.get("type") == "text" and x.get("text") != y.get("text"):
                    return False
    return True


def _only_restores(blocks: list[dict[str, Any]]) -> bool:
    return all(b.get("type") == "text" and str(b.get("text", "")).startswith("[ctxproxy restored") for b in blocks)


def evaluate(scenario: Scenario, policy: str, high_water: int, low_water: int, keep_tail: int = 8,
             judge: Any | None = None) -> Result:
    est = TokenEstimator()
    engine = CompressionEngine(est, policy, high_water, low_water, keep_tail)
    sid = f"eval-{scenario.name}-{policy}"
    reqs = scenario.requests()
    busts = 0
    times: list[float] = []
    hits = kept = checked = 0
    judge_hits = judge_n = 0
    valid = True
    last = None
    asked = {n.asked_at_turn: n for n in scenario.needles if n.asked_at_turn is not None}
    for body in reqs:
        t0 = time.perf_counter()
        res = engine.compress(sid, body)
        times.append((time.perf_counter() - t0) * 1000)
        if res.prefix_stable is False:
            busts += 1
        valid = valid and structurally_valid(body["messages"], res.body["messages"])
        last = res
        # is this an ask turn? (last message is the user's question)
        last_msg = body["messages"][-1]
        if isinstance(last_msg.get("content"), str) and last_msg["content"].startswith("What value is "):
            key = last_msg["content"].split("What value is ", 1)[1].split(" set to", 1)[0]
            nd = next((n for n in scenario.needles if n.key == key), None)
            if nd:
                checked += 1
                ctx = "\n".join(text_of(m.get("content")) for m in res.body["messages"])
                if f"{nd.key} = {nd.value}" in ctx:
                    hits += 1
                native = "\n".join(
                    text_of([b for b in m["content"] if not str(b.get("text", "")).startswith("[ctxproxy restored")])
                    if isinstance(m.get("content"), list) else m.get("content", "")
                    for m in res.body["messages"])
                if f"{nd.key} = {nd.value}" in native:
                    kept += 1
                if judge is not None:
                    judge_n += 1
                    if judge(res.body, nd):
                        judge_hits += 1
    assert last is not None
    final_ctx = "\n".join(text_of(m.get("content")) for m in last.body["messages"])
    read_paths = {b["input"]["file_path"] for m in scenario.messages if isinstance(m.get("content"), list)
                  for b in m["content"] if b.get("type") == "tool_use" and b.get("name") == "Read"}
    distractors = [n for n in scenario.needles if n.asked_at_turn is None and n.path in read_paths]
    d_elided = sum(1 for n in distractors if f"{n.key} = {n.value}" not in final_ctx) / len(distractors) if distractors else 0.0
    return Result(
        scenario=scenario.name, policy=policy, est_before=last.est_before, est_after=last.est_after,
        compression=last.est_after / max(1, last.est_before), needle_recall=hits / checked if checked else 1.0,
        needle_kept=kept / checked if checked else 1.0,
        needles_checked=checked, distractor_elided=d_elided, cache_busts=busts,
        compactions=engine.state(sid).compactions, restores=engine.state(sid).restores, valid=valid, ms_per_turn=statistics.mean(times),
        judge_accuracy=(judge_hits / judge_n) if judge_n else None,
    )


def make_judge(model: str = "claude-opus-5"):
    """Real-model grader. Only used with --judge; needs credentials."""
    from anthropic import Anthropic

    client = Anthropic()

    def judge(body: dict[str, Any], needle) -> bool:
        msgs = body["messages"] + []
        r = client.messages.create(model=model, max_tokens=256, system=body.get("system"),
                                   messages=msgs + [{"role": "user", "content": "Answer with just the value."}]
                                   if msgs[-1]["role"] == "assistant" else msgs)
        text = "".join(b.text for b in r.content if b.type == "text")
        return needle.value in text

    return judge


def run(policies: list[str], scenario_names: list[str], judge: bool = False,
        high_water: int = 24_000, low_water: int = 16_000) -> list[Result]:
    j = make_judge() if judge else None
    results: list[Result] = []
    for sn in scenario_names:
        sc = SCENARIOS[sn]()
        for p in policies:
            results.append(evaluate(sc, p, high_water, low_water, judge=j))
    return results


def print_results(results: list[Result]) -> None:
    t = Table(title="ctxproxy eval  (size: final prompt vs uncompressed · recall: needed facts present when asked · "
                    "distractors: unneeded files removed · busts: cache misses we caused)", pad_edge=False)
    for c in ("scenario", "policy", "before", "after", "size", "recall", "kept", "distractors", "busts", "compact",
              "restores", "valid", "ms", "judge"):
        t.add_column(c, justify="left" if c in ("scenario", "policy") else "right")
    for r in results:
        t.add_row(r.scenario, r.policy, f"{r.est_before:,}", f"{r.est_after:,}", f"{100*r.compression:.0f}%",
                  f"{100*r.needle_recall:.0f}% ({r.needles_checked})", f"{100*r.needle_kept:.0f}%",
                  f"{100*r.distractor_elided:.0f}%",
                  str(r.cache_busts), str(r.compactions), str(r.restores), "yes" if r.valid else "[red]NO[/red]",
                  f"{r.ms_per_turn:.1f}", "-" if r.judge_accuracy is None else f"{100*r.judge_accuracy:.0f}%")
    Console(width=140).print(t)


def run_cli(a: Any) -> None:
    policies = a.policy or list(POLICIES)
    names = list(SCENARIOS) if a.scenarios == "all" else a.scenarios.split(",")
    results = run(policies, names, judge=a.judge, high_water=a.high, low_water=a.low)
    print_results(results)
    print(f"band: compact when > {a.high:,} tokens, down to {a.low:,}")
    out = Path(a.out) if a.out else Path(__file__).parent / "results" / f"eval-{int(time.time())}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps([asdict(r) for r in results], indent=1))
    print(f"results → {out}")
