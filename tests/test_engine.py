import copy
import json

from ctxproxy.compress import CompressionEngine
from ctxproxy.tokens import TokenEstimator, text_of
from helpers import body, conversation


def _engine(policy="relevance", high=6000, low=3000, tail=4):
    return CompressionEngine(TokenEstimator(), policy, high, low, tail)


def test_below_high_water_is_untouched():
    eng = _engine(high=10_000_000, low=1_000_000)
    b = body(conversation(6))
    res = eng.compress("s", b)
    assert res.body is b and res.tokens_removed == 0 and not res.compaction_event and not res.applied


def test_compaction_reduces_below_low_water_and_keeps_structure():
    eng = _engine()
    b = body(conversation(12))
    original = copy.deepcopy(b)
    res = eng.compress("s", b)
    assert res.compaction_event and res.applied
    assert res.est_after < 0.6 * res.est_before
    # either we reached the target or every elidable block outside the tail is gone
    assert res.est_after <= eng.low_water * 1.2
    assert b == original, "engine must not mutate the caller's body"
    om, cm = original["messages"], res.body["messages"]
    assert len(om) == len(cm)
    for a, c in zip(om, cm):
        assert a["role"] == c["role"]
        if isinstance(a["content"], list):
            assert [x.get("type") for x in a["content"]] == [x.get("type") for x in c["content"]]
            for x, y in zip(a["content"], c["content"]):
                assert x.get("tool_use_id") == y.get("tool_use_id")
                if x["type"] == "tool_use":
                    assert x == y
        else:
            assert a["content"] == c["content"]  # user text is never rewritten


def test_stub_names_ref_and_recall_tool():
    eng = _engine()
    res = eng.compress("s", body(conversation(12)))
    e = res.applied[0]
    assert e.ref.startswith("r")
    assert f'recall_context("{e.ref}")' in e.stub
    assert eng.recall("s", e.ref) is e
    assert eng.recall("s", "r999") is None


def test_tail_is_protected():
    eng = _engine(tail=4)
    msgs = conversation(12)
    res = eng.compress("s", body(msgs))
    n = len(msgs)
    for e in res.applied:
        # every elided block lives outside the last `tail` messages
        idx = next(i for i, m in enumerate(res.body["messages"]) if isinstance(m["content"], list)
                   and any(e.stub == blk.get("content") or e.stub == blk.get("text") for blk in m["content"]))
        assert idx < n - 4


def test_prefix_frozen_between_compactions():
    """The heart of cache-safety: between compaction events, the compressed
    history must be a byte-stable prefix of the next request."""
    eng = _engine(high=6000, low=3000)
    msgs = conversation(12)
    res1 = eng.compress("s", body(msgs))
    assert res1.compaction_event
    # next turn: client appends two small messages -> no new compaction
    msgs2 = msgs + [{"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
                    {"role": "user", "content": "next"}]
    res2 = eng.compress("s", body(msgs2))
    assert not res2.compaction_event
    assert res2.prefix_stable is True
    assert res2.client_prefix_stable is True
    assert json.dumps(res2.body["messages"][: len(msgs)]) == json.dumps(res1.body["messages"])


def test_client_history_rewrite_is_attributed_to_client():
    eng = _engine(high=10_000_000, low=1_000_000)
    msgs = conversation(4)
    eng.compress("s", body(msgs))
    rewritten = copy.deepcopy(msgs)
    rewritten[1]["content"][0]["text"] = "edited by the client"
    res = eng.compress("s", body(rewritten))
    assert res.client_prefix_stable is False


def test_question_aware_restore_without_prefix_bust():
    eng = _engine(high=6000, low=3000, tail=4)
    msgs = conversation(12, needle_at=1)
    res1 = eng.compress("s", body(msgs))
    ctx1 = "\n".join(text_of(m["content"]) for m in res1.body["messages"])
    assert "SECRET_LIMIT_77 = 4242" not in ctx1, "needle should have been elided (old, unreferenced)"
    msgs2 = msgs + [{"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
                    {"role": "user", "content": "What is SECRET_LIMIT_77 set to in src/mod_1.py?"}]
    res2 = eng.compress("s", body(msgs2))
    assert res2.restored and res2.prefix_stable is True and not res2.compaction_event
    last = res2.body["messages"][-1]["content"]
    assert isinstance(last, list) and last[0]["text"].startswith("What is SECRET_LIMIT_77")
    assert "SECRET_LIMIT_77 = 4242" in last[-1]["text"]
    # replay on the following turn: same injection, still stable, not restored twice
    msgs3 = msgs2 + [{"role": "assistant", "content": [{"type": "text", "text": "4242"}]},
                     {"role": "user", "content": "thanks"}]
    res3 = eng.compress("s", body(msgs3))
    assert res3.prefix_stable is True and not res3.restored
    assert "SECRET_LIMIT_77 = 4242" in text_of(res3.body["messages"][len(msgs2) - 1]["content"])


def test_hindsight_recompute_brings_referenced_block_back_in_place():
    # band chosen so a handful of non-tail blocks survive each compaction
    eng = _engine(high=9000, low=8000, tail=4)
    msgs = conversation(12, needle_at=1)
    eng.compress("s", body(msgs))
    msgs2 = msgs + [{"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
                    {"role": "user", "content": "What is SECRET_LIMIT_77 set to in src/mod_1.py?"}]
    eng.compress("s", body(msgs2))
    # grow until the next compaction; relevance should now keep mod_1 natively
    msgs3 = msgs2 + conversation(3, start=100)[1:]
    res3 = eng.compress("s", body(msgs3))
    assert res3.compaction_event
    native = next(b["content"] for m in res3.body["messages"] if isinstance(m["content"], list)
                  for b in m["content"] if b.get("tool_use_id") == "toolu_2")  # the mod_1 read
    assert "SECRET_LIMIT_77 = 4242" in native


def test_passthrough_never_changes_anything():
    eng = _engine(policy="passthrough")
    b = body(conversation(20))
    res = eng.compress("s", b)
    assert res.body is b and res.applied == [] and not res.compaction_event and eng.state("s").compactions == 0


def test_mask_vs_relevance_on_superseded_read():
    """A file read twice: relevance elides the *older* copy first even when a
    newer big block would be the naive choice by size."""
    from helpers import big_file, read_turn
    msgs = [{"role": "user", "content": "start"}]
    msgs += read_turn(1, "a.py", big_file("a.py", 1, lines=150))
    msgs += read_turn(2, "b.py", big_file("b.py", 2, lines=60))
    msgs += read_turn(3, "a.py", big_file("a.py", 1, lines=150) + "\n# v2")
    msgs += [{"role": "assistant", "content": [{"type": "text", "text": "ok"}]}, {"role": "user", "content": "go"}] * 3
    eng = _engine(high=1000, low=900, tail=2)
    res = eng.compress("s", body(msgs))
    first = res.applied[0]
    assert first.path == "a.py" and any("superseded" in r for r in first.reasons)


def test_side_requests_do_not_count_as_client_rewrites():
    eng = _engine(high=10_000_000, low=1_000_000)
    main = conversation(4)
    eng.compress("s", body(main))
    # a side request (different system prompt, different opening) in the same session
    side = body([{"role": "user", "content": "Summarize this conversation title in 5 words"}], system="You write titles.")
    res_side = eng.compress("s", side)
    assert res_side.client_prefix_stable is None
    # the main loop continues and is still seen as a clean append
    res_main = eng.compress("s", body(main + [{"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
                                            {"role": "user", "content": "next"}]))
    assert res_main.client_prefix_stable is True


def test_refs_are_scoped_and_repeatable_after_restart():
    payload = body(conversation(12))
    eng = _engine()
    first = eng.compress("one", payload).applied[0]
    second = eng.compress("two", payload).applied[0]
    assert first.ref != second.ref
    assert eng.recall("two", first.ref) is None
    assert eng.recall("unknown", first.ref) is None
    assert _engine().compress("one", payload).applied[0].ref == first.ref


def test_tool_exclusions_and_mixed_content_survive_compaction():
    msgs = conversation(12)
    msgs[1]["content"][1]["name"] = "Keep"
    result = msgs[6]["content"][0]
    result["content"] = [{"type": "text", "text": result["content"]}, {"type": "image", "source": {}}]
    eng = CompressionEngine(TokenEstimator(), high_water=1000, low_water=500, keep_tail=2,
                            exclude_tools=frozenset({"Keep"}))
    res = eng.compress("s", body(msgs))
    assert res.applied
    assert res.body["messages"][:7] == msgs[:7]


def test_rewritten_history_reprotects_tail():
    eng = _engine(policy="mask")
    msgs = conversation(12)
    assert eng.compress("s", body(msgs)).applied
    assert eng.compress("s", body(msgs[:4])).body["messages"] == msgs[:4]


def test_skip_unprofitable_stubs_and_unrewritable_plain_strings():
    from helpers import read_turn
    msgs = read_turn(1, "x", "a" * 230) + [{"role": "assistant", "content": "b" * 2000}]
    res = _engine(high=100, low=50, tail=0).compress("s", body(msgs))
    assert not res.applied and res.est_before == res.est_after


def test_forward_reference_strength_counts_only_later_messages():
    from ctxproxy.compress.model import Block
    from ctxproxy.compress.relevance import score_blocks

    blocks = [
        Block(i, 0, "user", "tool_result", {}, "", str(j), idents=idents)
        for j, (i, idents) in enumerate([(0, {"a", "b"}), (0, {"a"}), (1, {"b"}), (2, {"b"})])
    ]
    scores = score_blocks(blocks, set())
    assert [round(s.score, 5) for s in scores] == [0.2125, 0.1, 0.3125, 0.3]
