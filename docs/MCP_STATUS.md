# MCP verification status

Updated 2026-12-15. Tested server revision [`771ebd9`](https://github.com/maddivikash/content-proxy/commit/771ebd9ba23fc74846249b2f414654a465f9393a).

## Server checks

- Fresh package install on macOS arm64 with Python 3.14. `ctxproxy mcp-check` negotiated stdio, discovered both standalone tools, and verified compression and exact recall.
- `CTXPROXY_TEST_TCP=1 python -m pytest -q` passed all 54 tests with the installed commands on PATH. Coverage includes both MCP modes, the README launch examples, and proxy-backed MCP calls against a local test service.
- [Main CI](https://github.com/maddivikash/content-proxy/actions/runs/49133399951) passed on Python 3.11 through 3.14. [MCP client CI](https://github.com/maddivikash/content-proxy/actions/runs/49132269647) passed for the same server revision.

## npm launcher

Published as [`@vikashmaddi/ctxproxy-mcp@0.1.0`](https://www.npmjs.com/package/@vikashmaddi/ctxproxy-mcp). Install with:

```sh
npx --yes --package=@vikashmaddi/ctxproxy-mcp@0.1.0 -- ctxproxy-mcp
```

- Registry install verified on macOS arm64 with Node 18+ and `uvx 0.13.15`. `initialize` negotiated MCP and `tools/list` returned both `compress_context` and `recall_excerpt`.
- Tool-call round trip from the registry build: 21,498 input characters compressed to a 331-character excerpt, then recovered byte-exactly through `recall_excerpt` pagination.
- The launcher pins the Python backend to reviewed commit [`631b0e0`](https://github.com/maddivikash/content-proxy/commit/631b0e0311751d8edaf9a0479d96f54a23318347), so registry installs run reviewed code regardless of later `main` changes.
- On first use, `uvx` downloads the pinned backend and a suitable Python runtime if the host lacks one. Node-only hosts therefore need network access on first launch.
- The [CI-log trial](../examples/ci_log_trial.py) extracted the Gemini workspace trust warning from a [failed run](https://github.com/maddivikash/content-proxy/actions/runs/49127164569) and recovered all 87,669 input characters in 22 pages. This maintainer-run trial uses this repository's own public log. Independent downstream use remains unverified.

### npm registry open check

The registry copy of `0.1.0` was published before `npm/README.md` was updated, so the npmjs.com page still shows the older pinned-tarball install command. That command works; the registry name also works. Refreshing the page needs a `0.1.1` publish, which is blocked: the account is `auth-and-writes` but no TOTP authenticator is enrolled, and the security-key prompt in the CLI approval page does not complete. Next step: enroll a TOTP authenticator app on the npm account, or set 2FA to `auth-only`, then publish `0.1.1` and update the version strings in `README.md`, `npm/README.md`, and this file.

## Clients

| Client | Verified level | Evidence |
| --- | --- | --- |
| Codex CLI 0.177.4, macOS arm64 | Tool discovery | Codex app server `mcpServerStatus/list` listed `compress_context` and `recall_excerpt`. |
| Claude Code 2.1.334, macOS arm64 | Connected | `claude mcp add` and `claude mcp get ctxproxy` returned Connected with a temporary profile. |
| Gemini CLI 0.73.0, Linux x64 | Connected | `gemini mcp list` returned Connected in a disposable trusted workspace. [CI job](https://github.com/maddivikash/content-proxy/actions/runs/49132269647/job/151137907179) |
| OpenCode 1.19.6, Linux x64 | Connected | `opencode mcp list` returned Connected from a temporary project config. [CI job](https://github.com/maddivikash/content-proxy/actions/runs/49132269647/job/151137906827) |
| Cursor CLI, Linux x64 | Tool discovery | The pinned Cursor Agent build exposed both tools via `cursor-agent mcp list-tools ctxproxy`. The Cursor editor UI remains unverified. [CI job](https://github.com/maddivikash/content-proxy/actions/runs/49132269647/job/151137907089) |
| VS Code 1.148.0, macOS arm64 | Tool calls and exact recall | The local VS Code MCP host started the server from `.vscode/mcp.json`. The VS Code language-model tool API called both tools and recovered the original text exactly. A signed-in Copilot Chat prompt remains unverified. |
| Claude Desktop 19.9903.1, macOS arm64 | Connected and listed tools | With a temporary `mcpServers` entry, the signed-in app logged a successful stdio connection, initialization, and `tools/list` response. The automated README launch test also exercised both tools. |

## Client UI follow-up

The matrix verifies local server compatibility at the levels shown above. For a model-driven smoke test, use the [README synthetic prompt](../README.md#choose-your-client) in Claude Desktop, the Cursor editor, or signed-in VS Code Copilot Chat. Record the client version and whether it called both tools and returned the exact original. For Claude Desktop, see the [MCP setup guide](https://modelcontextprotocol.io/docs/develop/connect-local-servers).

See [CONTRIBUTING.md](../CONTRIBUTING.md) for local test setup and [.github/workflows/mcp-clients.yml](../.github/workflows/mcp-clients.yml) for the isolated Linux client checks.
