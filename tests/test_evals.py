"""The harness itself must be trustworthy: passthrough is a clean control."""
from ctxproxy.evals.harness import evaluate, structurally_valid
from ctxproxy.evals.scenarios import SCENARIOS


def test_passthrough_is_a_clean_control():
    r = evaluate(SCENARIOS["small"](), "passthrough", 12_000, 8_000)
    assert r.compression == 1.0 and r.needle_recall == 1.0 and r.needle_kept == 1.0
    assert r.cache_busts == 0 and r.compactions == 0 and r.distractor_elided == 0.0 and r.valid


def test_relevance_compresses_and_keeps_needed_facts():
    r = evaluate(SCENARIOS["medium"](), "relevance", 12_000, 8_000)
    assert r.compression < 0.5 and r.needle_recall == 1.0 and r.valid


def test_structural_validator_catches_dropped_tool_result():
    sc = SCENARIOS["small"]()
    msgs = sc.messages
    bad = [m for m in msgs]
    bad[2] = {"role": "user", "content": []}
    assert not structurally_valid(msgs, bad)
    assert structurally_valid(msgs, msgs)
