"""Read a UTF-8 job log locally and test extraction and paged recall over MCP."""
import argparse
import asyncio
import json
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def trial(log, query, command):
    original = log.read_bytes().decode("utf-8")
    server = StdioServerParameters(command=command[0], args=command[1:])
    async with stdio_client(server) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()

            async def call(tool, arguments):
                result = await client.call_tool(tool, arguments)
                if result.model_dump(by_alias=True)["isError"]:
                    raise RuntimeError(result.content[0].text)
                return json.loads(result.content[0].text)

            excerpt = await call("compress_context", {"text": original, "query": query, "max_chars": 1600})
            print(excerpt["excerpt"])
            offset = 0
            pages = []
            while offset is not None:
                page = await call("recall_excerpt", {"ref": excerpt["ref"], "offset": offset})
                pages.append(page["text"])
                offset = page["next_offset"]
            if "".join(pages) != original:
                raise RuntimeError("Recalled text differs from input")
            print(f"Exact recall: {len(original)} characters in {len(pages)} pages.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("query")
    parser.add_argument("command", nargs="+", help="MCP launcher and its arguments")
    args = parser.parse_args()
    asyncio.run(trial(args.log, args.query, args.command))
