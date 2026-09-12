import json

from ctxproxy import mcp_server
from ctxproxy.report import statusline


def test_statusline_formats_and_handles_empty():
    assert statusline(None) == "ctxproxy: no traffic yet"
    line = statusline({"requests": 12, "savings_pct": 41.2, "cache_hit_ratio": 0.87, "tokens_removed": 123_456,
                       "net_saved": 1.2345})
    assert "▼41%" in line and "123.5k" in line and "$1.23" in line and "cache 87%" in line
    assert "▲" in statusline({"requests": 1, "savings_pct": 1, "cache_hit_ratio": 0, "tokens_removed": 10, "net_saved": -0.5})


def test_mcp_tools_use_proxy_http(monkeypatch):
    calls = []

    def fake_get(path, **params):
        calls.append(path)
        if path.startswith("/recall/"):
            return {"ref": "r1", "kind": "tool_result", "tool_name": "Read", "path": "a.py",
                    "content": {"type": "tool_result", "content": "FULL TEXT"}}
        if path == "/stats.json":
            return {"totals": {}, "sessions": [{"session_id": "abc", "requests": 3, "prompt_tokens": 10, "tokens_removed": 5,
                                                  "savings_pct": 33.3, "cache_hit_ratio": 0.5, "compactions": 1, "busts_ours": 0,
                                                  "busts_client": 0, "gross_saved": 0.1, "penalty": 0, "net_saved": 0.1, "cost_total": 1}]}
        if path.startswith("/stats/"):
            return {"summary": {}, "elisions": [{"ref": "r1", "kind": "tool_result", "tool_name": "Read", "path": "a.py",
                                                 "est_tokens": 100, "score": 0.12, "reasons": ["old"]}]}
        if path.startswith("/explain/"):
            return {"policy": "relevance", "compaction_event": False}
        raise AssertionError(path)

    monkeypatch.setattr(mcp_server, "_get", fake_get)
    assert "FULL TEXT" in mcp_server.recall_context("r1")
    assert json.loads(mcp_server.session_savings())["session_id"] == "abc"
    assert "r1" in mcp_server.list_elided()
    assert json.loads(mcp_server.explain_compression())["policy"] == "relevance"
    # tools are registered on the MCP server
    names = {t.name for t in mcp_server.mcp._tool_manager.list_tools()}
    assert {"recall_context", "session_savings", "explain_compression", "list_elided"} <= names
