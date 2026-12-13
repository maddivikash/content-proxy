"""MCP server (stdio) so the coding agent can talk to the proxy.

Tools:
  recall_context(ref)         -> the full original content of an elided block
  session_savings(session_id) -> the ledger's numbers for a session (or latest)
  explain_compression(...)    -> what the last compaction did and why
  list_elided(session_id)     -> every elided block with score + reasons

The server is stateless; it calls the running proxy over HTTP so restarts and
multiple agents are fine. Register with:
  claude mcp add ctxproxy -- ctxproxy mcp
"""
from __future__ import annotations

import json
import os

import httpx
try:  # mcp >= 2
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP

PROXY_URL = os.environ.get("CTXPROXY_URL", "http://127.0.0.1:8787").rstrip("/")
mcp = FastMCP("ctxproxy")


def _get(path: str, **params: str) -> dict:
    try:
        r = httpx.get(PROXY_URL + path, params={k: v for k, v in params.items() if v}, timeout=10.0)
    except httpx.HTTPError as exc:
        return {"error": f"ctxproxy is not reachable at {PROXY_URL} ({exc.__class__.__name__}). "
                         "Start it with `ctxproxy serve` or set CTXPROXY_URL."}
    if r.status_code >= 400:
        try:
            return r.json()
        except ValueError:
            return {"error": f"ctxproxy returned HTTP {r.status_code}"}
    return r.json()


@mcp.tool()
def recall_context(ref: str, session_id: str = "") -> str:
    """Restore the full content of a block the ctxproxy elided from context.
    `ref` is the id shown in the stub, use the exact value. For ambiguous legacy refs, supply session_id."""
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
    s = next((x for x in sessions if x["session_id"].startswith(session_id)), sessions[0]) if session_id else sessions[0]
    return json.dumps({k: s[k] for k in (
        "session_id", "requests", "prompt_tokens", "tokens_removed", "savings_pct", "cache_hit_ratio",
        "compactions", "busts_ours", "busts_client", "gross_saved", "penalty", "net_saved", "cost_total")}, indent=1)


@mcp.tool()
def explain_compression(session_id: str = "latest") -> str:
    """Explain the proxy's most recent compression decision for a session: what was elided and why."""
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
    d = _get(f"/stats/{sid}.json")
    if "error" in d:
        return d["error"]
    lines = [f"{e['ref']:>5}  {e['kind']:<11} {e.get('tool_name') or '':<10} {e.get('path') or '':<40} ~{e['est_tokens']:>6} tok  score {e['score']:.2f}  {'; '.join(e['reasons'])}"
             for e in d["elisions"]]
    return "\n".join(lines) or "nothing elided yet"


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
