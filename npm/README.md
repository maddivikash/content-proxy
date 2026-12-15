# ctxproxy MCP launcher

Requires Node.js 18+, Git, and [uv](https://docs.astral.sh/uv/) with `uvx` on PATH. On first use, uv downloads the pinned Python backend and its dependencies, including a suitable Python runtime if needed.

Run the following as your MCP client's stdio command. The process waits for MCP input.

```sh
npx --yes --package=@vikashmaddi/ctxproxy-mcp@0.1.1 -- ctxproxy-mcp
```

The server exposes `compress_context` and `recall_excerpt`. Keep the same server process alive when recalling a reference. See the [project guide](https://github.com/maddivikash/content-proxy#choose-your-client) for client setup and tool limits.
