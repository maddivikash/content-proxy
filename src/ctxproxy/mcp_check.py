"""Smoke-test the installed standalone executable without a model or proxy."""
import asyncio
import json
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def check() -> None:
    exe = Path(sys.argv[0]).with_name("ctxproxy-mcp" + (".exe" if sys.platform == "win32" else ""))
    if not exe.is_file():
        raise SystemExit("ctxproxy-mcp not found beside ctxproxy. Reinstall the package in this environment.")
    params = StdioServerParameters(command=str(exe.absolute()))
    async with asyncio.timeout(30), stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            names = {tool.name for tool in (await client.list_tools()).tools}
            if names != {"compress_context", "recall_excerpt"}:
                raise RuntimeError(f"Unexpected tool list: {sorted(names)}")
            log = "ok\n" * 300 + "ERROR marker_42\n" + "ok\n" * 300
            result = await client.call_tool("compress_context", {"text": log, "query": "marker_42", "max_chars": 350})
            excerpt = json.loads(result.content[0].text)
            page = await client.call_tool("recall_excerpt", {"ref": excerpt["ref"]})
            if ("marker_42" not in excerpt["excerpt"] or len(excerpt["excerpt"]) > 350
                    or json.loads(page.content[0].text)["text"] != log):
                raise RuntimeError("MCP excerpt or recall verification failed")
    print(f"MCP OK — {exe.absolute()} — compress_context and recall_excerpt passed")
