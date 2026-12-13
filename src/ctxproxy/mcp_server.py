"""Local stdio MCP tools with optional HTTP proxy integration."""
from __future__ import annotations

import json
import os
import re

import httpx

from .excerpts import compress_context, recall_excerpt

try:  # mcp >= 2
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP

PROXY_URL = os.environ.get("CTXPROXY_URL", "http://127.0.0.1:8787").rstrip("/")
mcp = FastMCP("ctxproxy")
offline = FastMCP("ctxproxy-local")
for server in (offline, mcp):
    server.tool()(compress_context)
    server.tool()(recall_excerpt)


def _valid_id(value: str) -> bool:
    return value not in (".", "..") and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value))


def _get(path: str, **params: str) -> dict:
    try:
        r = httpx.get(PROXY_URL + path, params={k: v for k, v in params.items() if v}, timeout=10.0, trust_env=False)
    except httpx.HTTPError as exc:
        return {"error": f"ctxproxy is not reachable at {PROXY_URL} ({exc.__class__.__name__}). "
                         "Start it with `ctxproxy serve` or set CTXPROXY_URL."}
    try:
        data = r.json()
    except ValueError:
        data = None
    if not isinstance(data, dict) or (not r.is_success and "error" not in data):
        return {"error": f"Unexpected ctxproxy response (HTTP {r.status_code}). Check CTXPROXY_URL."}
    return data


@mcp.tool()
def recall_context(ref: str, session_id: str = "") -> str:
    """Restore the full content of a block the ctxproxy elided from context.
    `ref` is the id shown in the stub, use the exact value. For ambiguous legacy refs, supply session_id."""
    if not re.fullmatch(r"r[0-9a-f]{1,24}", ref) or (session_id and not _valid_id(session_id)):
        return "Invalid reference or session ID."
    d = _get(f"/recall/{ref}", session=session_id)
    if "error" in d:
        return d["error"]
    content = d["content"]
    if isinstance(content, dict):
        content = content.get("content") if content.get("type") == "tool_result" else content.get("text", content)
    if not isinstance(content, str):
        content = json.dumps(content, indent=1)
    head = f"[{ref}] {d.get('tool_name') or d.get('kind')} {d.get('path') or ''}".strip()
    return head + "\n" + content


@mcp.tool()
def session_savings(session_id: str = "") -> str:
    """Token and cost savings ctxproxy has achieved in a session (default: the most recent one)."""
    stats = _get("/stats.json")
    if "error" in stats:
        return stats["error"]
    sessions = stats["sessions"]
    if not sessions:
        return "ctxproxy has not seen any traffic yet."
    s = sessions[0]
    if session_id:
        matches = [x for x in sessions if x["session_id"].startswith(session_id)]
        exact = next((x for x in matches if x["session_id"] == session_id), None)
        if not exact and len(matches) != 1:
            return "Unknown or ambiguous session. Supply the full session ID."
        s = exact or matches[0]
    return json.dumps({k: s[k] for k in (
        "session_id", "requests", "prompt_tokens", "tokens_removed", "savings_pct", "cache_hit_ratio",
        "compactions", "busts_ours", "busts_client", "gross_saved", "penalty", "net_saved", "cost_total")}, indent=1)


@mcp.tool()
def explain_compression(session_id: str = "latest") -> str:
    """Explain the proxy's most recent compression decision for a session: what was elided and why."""
    if session_id and not _valid_id(session_id):
        return "Invalid session ID."
    return json.dumps(_get(f"/explain/{session_id or 'latest'}"), indent=1)


@mcp.tool()
def list_elided(session_id: str = "") -> str:
    """List every block elided in a session with ref ids, sizes, relevance scores and reasons."""
    stats = _get("/stats.json")
    if "error" in stats:
        return stats["error"]
    if not stats["sessions"]:
        return "no sessions"
    sid = session_id or stats["sessions"][0]["session_id"]
    if not _valid_id(sid):
        return "Invalid session ID."
    d = _get(f"/stats/{sid}.json")
    if "error" in d:
        return d["error"]
    lines = [f"{e['ref']:>5}  {e['kind']:<11} {e.get('tool_name') or '':<10} {e.get('path') or '':<40} ~{e['est_tokens']:>6} tok  score {e['score']:.2f}  {'; '.join(e['reasons'])}"
             for e in d["elisions"]]
    return "\n".join(lines) or "nothing elided yet"


def standalone() -> None:
    offline.run(transport="stdio")


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
