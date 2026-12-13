import pytest

from ctxproxy.ledger import Ledger, RequestRecord
from ctxproxy.pricing import Usage


def _rec(session="s1", removed=1000, prompt=(0, 9000, 1000), prefix_stable=True, client_stable=True, model="claude-sonnet-5"):
    inp, read, write = prompt
    return RequestRecord(
        session_id=session, model=model, stream=True, status=200, latency_ms=10, compress_ms=1,
        est_before=10_000, est_after=10_000 - removed, tokens_removed=removed, chars_removed=removed * 4,
        usage=Usage(input_tokens=inp, cache_read_input_tokens=read, cache_creation_input_tokens=write, output_tokens=50),
        compaction=False, prefix_stable=prefix_stable, client_prefix_stable=client_stable,
        elisions_active=3, elisions_new=0,
    )


def test_money_prices_removed_tokens_at_blended_rate():
    m = _rec().money()
    # 9000 cached @0.2 + 1000 write @2.5 => blended 0.43 $/M; removed 1000 => $0.00043
    assert m["gross_saved"] == pytest.approx(1000 * ((9000 * 0.2 + 1000 * 2.5) / 10_000) / 1e6)
    assert m["penalty"] == 0.0
    assert m["net_saved"] == pytest.approx(m["gross_saved"])


def test_penalty_only_for_busts_we_caused():
    ours = _rec(prefix_stable=False, client_stable=True, prompt=(0, 0, 10_000)).money()
    assert ours["penalty"] == pytest.approx(10_000 * (2.5 - 0.2) / 1e6)
    assert ours["net_saved"] < ours["gross_saved"]
    theirs = _rec(prefix_stable=False, client_stable=False, prompt=(0, 0, 10_000)).money()
    assert theirs["penalty"] == 0.0


def test_session_rollup(tmp_path):
    led = Ledger(tmp_path / "l.db")
    led.record(_rec())
    led.record(_rec(prefix_stable=False, client_stable=True, prompt=(0, 0, 10_000)))
    led.record(_rec(session="s2", removed=0))
    s = led.session_summary("s1")
    assert s["requests"] == 2 and s["tokens_removed"] == 2000 and s["prompt_tokens"] == 20_000
    assert s["baseline_prompt_tokens"] == 22_000 and s["savings_pct"] == pytest.approx(100 * 2000 / 22_000)
    assert s["busts_ours"] == 1 and s["busts_client"] == 0
    assert s["cache_hit_ratio"] == pytest.approx(9000 / 20_000)
    assert led.totals()["requests"] == 3
    assert [x["session_id"] for x in led.sessions()][0] == "s2"  # newest first
    assert led.latest_session_id() == "s2"
    assert led.session_summary("nope") is None


def test_elisions_roundtrip_and_calibration(tmp_path):
    from ctxproxy.compress.engine import Elision
    led = Ledger(tmp_path / "l.db")
    e = Elision(ref="r1", fp="fp", kind="tool_result", tool_name="Read", path="a.py", est_tokens=100, chars=400,
                stub="[stub]", reasons=["old"], score=0.1, original={"type": "tool_result", "content": "FULL"})
    led.record_elisions("s1", [e])
    led.record_elisions("s1", [e])  # idempotent
    got = led.recall("r1", "s1")
    assert got["original"]["content"] == "FULL" and got["reasons"] == ["old"]
    assert led.recall("r9") is None
    assert len(led.elisions("s1")) == 1
    led.save_calibration("m", 3.3)
    led.save_calibration("m", 3.4)
    assert led.load_calibration() == {"m": 3.4}


def test_forget_and_merge(tmp_path):
    led = Ledger(tmp_path / "l.db")
    led.record(_rec(session="anon-1"))
    led.record(_rec(session="anon-2"))
    led.record(_rec(session="real"))
    assert led.merge("anon-", "real") == 2
    assert led.session_summary("real")["requests"] == 3 and led.session_summary("anon-1") is None
    led.record(_rec(session="demo-9"))
    assert led.forget("demo-") == 1 and led.session_summary("demo-9") is None


def test_no_billing_means_no_claimed_savings():
    m = _rec(prompt=(0, 0, 0)).money()
    assert m["gross_saved"] == 0.0 and m["net_saved"] == 0.0


def test_label(tmp_path):
    led = Ledger(tmp_path / "l.db")
    led.record(_rec(session="s1"))
    led.label("s1", project="my-app", title="fix tests")
    s = led.session_summary("s1")
    assert s["project"] == "my-app" and s["title"] == "fix tests"


def test_literal_prefix_and_new_merge_target(tmp_path):
    led = Ledger(tmp_path / "ledger.db")
    for sid in ("a_1", "ab1", "a%2"):
        led.record(_rec(session=sid))
    assert led.forget("a_") == 1
    assert led.merge("a%", "new") == 1
    assert led.session_summary("new")["requests"] == 1
    assert led.session_summary("ab1")
    with pytest.raises(ValueError):
        led.forget("")


def test_legacy_ref_ambiguity_and_atomic_merge(tmp_path):
    import sqlite3
    from ctxproxy.compress.engine import Elision
    led = Ledger(tmp_path / "ledger.db")
    for sid in ("a", "b"):
        led.record(_rec(session=sid))
        led.record_elisions(sid, [Elision("r1", sid, "tool_result", None, None, 50, 200, "", [], 0, sid)])
    assert led.recall("r1") is None
    with pytest.raises(sqlite3.IntegrityError):
        led.merge("a", "b")
    for sid in ("a", "b"):
        assert led.recall("r1", sid)["original"] == sid
        assert led.session_summary(sid)["requests"] == 1
