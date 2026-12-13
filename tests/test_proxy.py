"""End-to-end: real HTTP through the proxy to the mock upstream (in-process)."""
import json
import os
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from starlette.testclient import TestClient

from ctxproxy.config import Settings
from ctxproxy.mock_upstream import MockUpstream
from ctxproxy.server import ProxyApp
from helpers import body, conversation


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(app):
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=srv.run, daemon=True).start()
    deadline = time.monotonic() + 10
    while not srv.started:
        if time.monotonic() > deadline:
            raise RuntimeError("test server did not start")
        time.sleep(0.02)
    return srv, port


@pytest.fixture
def stack(tmp_path):
    mock = MockUpstream()
    s = Settings(db_path=tmp_path / "ledger.db", high_water=6000, low_water=3000, keep_tail=4,
                 record_dir=None, upstream="http://mock", exact_counting=True)
    if os.getenv("CTXPROXY_TEST_TCP") == "1":
        upstream, up_port = _serve(mock.app)
        try:
            s.upstream = f"http://127.0.0.1:{up_port}"
            proxy = ProxyApp(s)
            server, px_port = _serve(proxy.app)
            try:
                yield mock, proxy, httpx.Client(base_url=f"http://127.0.0.1:{px_port}", timeout=30)
            finally:
                server.should_exit = True
        finally:
            upstream.should_exit = True
    else:
        proxy = ProxyApp(s, transport=httpx.ASGITransport(app=mock.app))
        yield mock, proxy, TestClient(proxy.app)


def _drain(r):
    return b"".join(r.iter_bytes())


def test_stream_passthrough_records_usage_and_savings(stack):
    mock, proxy, client = stack
    b = body(conversation(12), stream=True, metadata={"user_id": json.dumps({"device_id": "d", "session_id": "11111111-2222"})})
    b["system"] = "You are a coding agent.\n# Environment\n - Primary working directory: /Users/me/Projects/my-app\n"
    with client as c:
        with c.stream("POST", "/v1/messages", json=b, headers={"x-api-key": "k", "anthropic-version": "2023-06-01"}) as r:
            assert r.status_code == 200
            assert r.headers["x-ctxproxy-session"] == "11111111-2222"
            assert int(r.headers["x-ctxproxy-tokens-removed"]) > 0
            assert r.headers["x-ctxproxy-compaction"] == "1"
            raw = _drain(r)
    events = [json.loads(l[5:]) for l in raw.decode().splitlines() if l.startswith("data:")]
    assert events[0]["type"] == "message_start" and events[-1]["type"] == "message_stop"
    time.sleep(0.2)
    s = proxy.ledger.session_summary("11111111-2222")
    assert s and s["requests"] == 1 and s["prompt_tokens"] > 0 and s["tokens_removed"] > 0
    assert s["compactions"] == 1
    assert s["project"] == "my-app" and s["title"] == "Fix the failing tests."
    # the upstream saw the compressed body, with auth forwarded and stubs present
    sent = mock.requests[-1]
    assert sent["messages"][0] == b["messages"][0]
    assert any("[ctxproxy elided" in json.dumps(m) for m in sent["messages"])
    # exact anchoring via count_tokens ran (mock bills 3.6 chars/token, same as our prior)
    row = proxy.ledger.requests("11111111-2222")[0]
    assert row["exact_removed"] is not None and abs(row["exact_removed"] - row["tokens_removed"]) < 0.15 * row["tokens_removed"]


def test_non_stream_and_prefix_stability_across_turns(stack):
    mock, proxy, client = stack
    msgs = conversation(12)
    with client as c:
        r1 = c.post("/v1/messages", json=body(msgs), headers={"x-ctxproxy-session": "sess"})
        assert r1.status_code == 200 and r1.json()["usage"]["output_tokens"] == 12
        msgs2 = msgs + [{"role": "assistant", "content": [{"type": "text", "text": "ok"}]}, {"role": "user", "content": "next"}]
        r2 = c.post("/v1/messages", json=body(msgs2), headers={"x-ctxproxy-session": "sess"})
        assert r2.headers["x-ctxproxy-compaction"] == "0"
        assert int(r2.headers["x-ctxproxy-session-tokens-removed"]) > 0
    time.sleep(0.2)
    rows = proxy.ledger.requests("sess")
    newest, first = rows[0], rows[1]
    assert first["prefix_stable"] is None and newest["prefix_stable"] == 1
    # the mock's cache saw the compressed prefix again -> cache_read > 0 on turn 2
    assert newest["cache_read"] > 0 and newest["penalty"] == 0
    assert proxy.ledger.session_summary("sess")["busts_ours"] == 0


def test_stats_recall_explain_and_dashboard(stack):
    mock, proxy, client = stack
    with client as c:
        c.post("/v1/messages", json=body(conversation(12)), headers={"x-ctxproxy-session": "sess"})
        time.sleep(0.2)
        st = c.get("/stats.json").json()
        assert st["totals"]["requests"] == 1 and st["sessions"][0]["session_id"] == "sess"
        detail = c.get("/stats/sess.json").json()
        ref = detail["elisions"][0]["ref"]
        rec = c.get(f"/recall/{ref}", params={"session": "sess"}).json()
        assert rec["ref"] == ref and "value_" in json.dumps(rec["content"])
        assert c.get("/recall/r999").status_code == 404
        ex = c.get("/explain/latest").json()
        assert ex["compaction_event"] is True and ex["active_elisions"] > 0
        html = c.get("/dashboard").text
        assert "ctxproxy" in html and "sess" in html
        assert c.get("/health").json()["ok"] is True


def test_anonymous_session_is_stable_hash_and_bad_json_passes_through(stack):
    mock, proxy, client = stack
    with client as c:
        h = c.post("/v1/messages", json=body(conversation(2)), headers={"x-claude-code-session-id": "cc-uuid-1"}).headers
        assert h["x-ctxproxy-session"] == "cc-uuid-1"
        a = c.post("/v1/messages", json=body(conversation(2))).headers["x-ctxproxy-session"]
        b = c.post("/v1/messages", json=body(conversation(3))).headers["x-ctxproxy-session"]
        assert a == b and a.startswith("anon-")
        r = c.post("/v1/messages", content=b"not json", headers={"content-type": "application/json"})
        assert r.status_code >= 400  # upstream rejected it; we did not crash
        # unrelated endpoints pass straight through
        ct = c.post("/v1/messages/count_tokens", json={"model": "m", "messages": [{"role": "user", "content": "x" * 36}]})
        assert ct.json()["input_tokens"] == 14


def test_private_recording_and_recall_scope(stack, tmp_path):
    _, proxy, client = stack
    proxy.settings.record_dir = tmp_path
    with client as c:
        payload = body(conversation(12), metadata={"user_id": json.dumps({"session_id": "../bad/☃"})})
        response = c.post("/v1/messages", json=payload)
        sid = response.headers["x-ctxproxy-session"]
        assert sid.startswith("sid-")
        recording, = tmp_path.glob("*.json")
        assert json.loads(recording.read_bytes()) == payload
        ref = proxy.ledger.elisions(sid)[0]["ref"]
        assert c.get(f"/recall/{ref}?session=other").status_code == 404
        assert c.get(f"/recall/{ref}").status_code == 200
        for limit in ("-1", "0", "bad"):
            assert c.get("/timeline.json", params={"limit": limit}).status_code == 400


@pytest.mark.parametrize("stream", [True, False])
def test_query_forwarding_and_compressed_responses(tmp_path, stream):
    import gzip

    def upstream(request):
        assert request.url.params.get_list("tag") == ["a", "b"]
        assert request.headers["x-api-key"] == "test"
        assert "x-ctxproxy-session" not in request.headers
        data = b'data: {"type":"message_delta","usage":{"output_tokens":8}}\n\n' if stream else b'{"ok":true}'
        return httpx.Response(200, headers={"content-encoding": "gzip"},
                              stream=httpx.ByteStream(gzip.compress(data)))

    proxy = ProxyApp(Settings(db_path=tmp_path / "test.db", record_dir=None), transport=httpx.MockTransport(upstream))
    with TestClient(proxy.app) as client:
        r = client.post("/v1/messages?tag=a&tag=b", json=body(conversation(1), stream=stream),
                        headers={"x-ctxproxy-session": "test", "x-api-key": "test"})
        assert "content-encoding" not in r.headers
        if stream:
            assert r.content.startswith(b"data:")
            assert proxy.ledger.requests("test")[0]["output_tokens"] == 8
        else:
            assert r.json()["ok"]


@pytest.mark.skipif(os.getenv("CTXPROXY_TEST_TCP") != "1", reason="requires a loopback listener")
async def test_mcp_tools_against_running_proxy(stack):
    """Use MCP over stdio, proxy over TCP and only a synthetic upstream."""
    import asyncio
    import sys
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    _, proxy, client = stack
    sid = "example-session"
    with client as c:
        payload = body(conversation(12))
        response = c.post("/v1/messages", json=payload, headers={"x-ctxproxy-session": sid})
        response.raise_for_status()
        ref = proxy.ledger.elisions(sid)[0]["ref"]
        params = StdioServerParameters(command=sys.executable, args=["-m", "ctxproxy.cli", "mcp"],
                                       env={"CTXPROXY_URL": str(c.base_url)})
        async with asyncio.timeout(30), stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()

                async def call(name, **args):
                    result = await session.call_tool(name, args)
                    assert not result.model_dump(by_alias=True)["isError"]
                    return result.content[0].text

                summary = json.loads(await call("session_savings", session_id=sid))
                assert summary["tokens_removed"] > 0 and summary["requests"] == 1
                assert ref in await call("list_elided", session_id=sid)
                assert json.loads(await call("explain_compression", session_id=sid))["compaction_event"]
                assert "value_" in await call("recall_context", session_id=sid, ref=ref)
                assert "unknown ref" in await call("recall_context", session_id="other", ref=ref)
