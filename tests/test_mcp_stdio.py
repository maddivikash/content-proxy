"""Exercise real stdio negotiation, discovery and tool calls without provider credentials."""
import asyncio
import json
import shutil

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ctxproxy import excerpts, mcp_server


@pytest.mark.parametrize("standalone", [True, False])
async def test_stdio_roundtrip(standalone, tmp_path):
    command = shutil.which("ctxproxy")
    # Invoking pytest via a venv's absolute Python does not necessarily update PATH.
    import sys
    from pathlib import Path
    local = Path(sys.executable).with_name("ctxproxy")
    if local.exists():
        command = str(local)
    assert command
    args = ["mcp", "--standalone"] if standalone else ["mcp"]
    params = StdioServerParameters(command=command, args=args, cwd=str(tmp_path))
    async with asyncio.timeout(25), stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            names = {t.name for t in (await client.list_tools()).tools}
            expected = {"compress_context", "recall_excerpt"}
            if not standalone:
                expected.update({"recall_context", "list_elided", "session_savings", "explain_compression"})
            assert names == expected
            text = "routine line\n" * 400 + "ERROR missing_widget ☃\n" + "ok\n" * 300
            result = await client.call_tool("compress_context", {
                "text": text, "query": "missing_widget", "max_chars": 350})
            assert not result.model_dump(by_alias=True)["isError"]
            data = json.loads(result.content[0].text)
            assert "missing_widget" in data["excerpt"] and len(data["excerpt"]) <= 350
            pieces = []
            offset = 0
            while offset is not None:
                page = await client.call_tool("recall_excerpt", {"ref": data["ref"], "offset": offset})
                assert not page.model_dump(by_alias=True)["isError"]
                part = json.loads(page.content[0].text)
                pieces.append(part["text"])
                offset = part["next_offset"]
            assert "".join(pieces) == text
            bad = await client.call_tool("recall_excerpt", {"ref": "unknown"})
            assert bad.model_dump(by_alias=True)["isError"]


def test_local_limits_and_expiry(monkeypatch):
    monkeypatch.setattr(excerpts, "_cache", excerpts.OrderedDict())
    first = excerpts.compress_context("short")
    assert first["excerpt"] == "short" and not first["truncated"]
    for _ in range(32):
        excerpts.compress_context("x" * 800, max_chars=256)
    with pytest.raises(ValueError, match="expired"):
        excerpts.recall_excerpt(first["ref"])
    with pytest.raises(ValueError):
        excerpts.compress_context("x" * 1_000_001)


def test_no_fallback_to_unrelated_session(monkeypatch):
    monkeypatch.setattr(mcp_server, "_get", lambda path: {"sessions": [
        {"session_id": "abc"}, {"session_id": "abd"}]})
    for sid in ("ab", "other"):
        assert "ambiguous" in mcp_server.session_savings(sid)
    assert "Invalid" in mcp_server.explain_compression("../stats")
    assert "Invalid" in mcp_server.recall_context("../stats")
