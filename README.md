# ctxproxy — context-management proxy for agentic coding tools

A drop-in HTTP proxy between your coding agent (Claude Code, or anything that
speaks the Anthropic Messages API) and the model. It intercepts every request,
compresses the conversation context by relevance, streams the response back
unchanged, and **estimates savings per session** —
in tokens, in dollars, net of the prompt-cache misses it caused.

```
Claude Code ──ANTHROPIC_BASE_URL──▶ ctxproxy ──▶ api.anthropic.com
                                      │
                       SQLite ledger ◀┘  ▶ stats · dashboard · statusline · MCP tools
```

Use Python 3.11+ on a trusted single-user machine. Keep the server on loopback. **The dashboard and recall API are unauthenticated, and the SQLite ledger stores original elided content.** Read [Security and privacy](SECURITY.md) before using real code.

[Contributing](CONTRIBUTING.md) · [MIT license](LICENSE) · [Research](docs/RESEARCH.md)

## Why this is not "just truncate old messages"

Context compression fails silently. The model's output still reads fluently
after the fact it needed has been dropped. The offline harness compares prompt size, fact retention and cache behavior against two baselines.

| Principle | What ctxproxy does | Source |
|---|---|---|
| Compare inexpensive observation masking | The mask policy replaces stale tool results with stubs without an extra model call | JetBrains "The Complexity Trap", NeurIPS'25 DL4Code |
| KV-cache hit rate is the metric, not token count | Elision set is **frozen between compaction events** so the prompt prefix stays byte-identical; the ledger tracks cache reads/writes and charges the proxy for busts it caused | Manus context-engineering post; Anthropic prompt-caching docs |
| Compression must be reversible | Every elided block gets a ref id; the agent can `recall_context("r02a3d13dc1d6a6a8c259f5bf")` over MCP, and the proxy **auto-restores** a block when a new user message references it | MemGPT; Manus |
| Relevance, not recency | Blocks are scored by rarity-weighted forward references, question overlap, working set, errors, duplicate reads | LongLLMLingua; Selective Context |
| Put needed material at the edges | Auto-restored content is appended at the tail of the newest message, never in the middle | "Lost in the Middle" |
| Measure honestly | Savings are computed from the provider's billed `usage`, priced at the session's blended cached/uncached rate, minus penalties; `count_tokens` anchors estimates at compaction events | Anthropic pricing docs |

## Quick start

```bash
git clone https://github.com/maddivikash/content-proxy.git
cd content-proxy
python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"

ctxproxy demo            # offline: mock API + proxy + 40-turn synthetic agent session
ctxproxy eval            # the harness: 3 policies × 5 scenarios
ctxproxy setup           # prints the Claude Code wiring below
```

Wire it into Claude Code:

```bash
ctxproxy serve                                   # terminal 1, keep running
export ANTHROPIC_BASE_URL=http://127.0.0.1:8787  # terminal 2, then run `claude`
claude mcp add ctxproxy -- ctxproxy mcp          # recall + savings tools for the agent
```

Live savings in the Claude Code status bar (`~/.claude/settings.json`):

```json
{ "statusLine": { "type": "command", "command": "ctxproxy statusline" } }
```

which renders e.g. `ctxproxy ▼38% ctx · saved 121.4k tok · net $0.42 · cache 91% · 57 req`.

## How the savings are tracked (per session)

Every proxied request writes one row to `~/.ctxproxy/ledger.db`:

* **billed prompt tokens** = `input + cache_creation + cache_read` from the provider's `usage` (ground truth, parsed from the SSE `message_start`/`message_delta` events or the JSON body)
* **tokens removed** = estimated size of the elided content. The estimator's chars-per-token ratio is re-calibrated from every real response, and at each compaction event two free `count_tokens` calls (original vs compressed) anchor the exact number
* **gross saved $** = removed tokens × the blended $/token this request actually paid (so a hot cache does not inflate the claim)
* **penalty $** = extra cache-write cost on requests where *our* rewrite broke the prefix while the client's own history was a clean append
* **net saved $** = gross − penalty. This is the number in the statusline; it can be negative, and the report will say so

Sessions are attributed from `x-ctxproxy-session`, else Claude Code's `x-claude-code-session-id` header (also present as JSON in `metadata.user_id`), else a hash of system prompt + first user message. Each session is labelled with the **project** (the working directory, read from Claude Code's own transcript under `~/.claude/projects/`) and the **first prompt** you typed, so the dashboard shows names, not hashes.

Housekeeping: `ctxproxy forget <prefix>` deletes sessions (e.g. `demo-`), `ctxproxy merge <prefix> <session-id>` re-attributes them, `ctxproxy label <id|latest> --project X --title Y` renames by hand. `ctxproxy demo` writes to a separate `~/.ctxproxy/demo.db` so dummy data never mixes with real sessions. Set `CTXPROXY_RECORD=<dir>` to save every raw request body for offline replay (off by default; bodies contain your code).

Look at it with `ctxproxy stats`, `ctxproxy stats --session latest`, or the live dashboard at `http://127.0.0.1:8787/dashboard`. The agent itself can ask via the MCP tool `session_savings`.

### Dashboard

Served by the proxy itself (no build step, no external scripts, refreshes every 5 s):

* **Overview**: net saved, context reduction, billed vs would-have-been prompt tokens, cache hit ratio, spend; a per-request chart of what you paid vs what you would have paid; cumulative gross vs net savings across all sessions; cache hit ratio with compaction events marked; and the sessions table.
* **Per session** (click a row, or `#session=<id>`): the same charts by turn, every request with its prefix status (`stable`, `bust (proxy)`, `bust (client)`), and every elided block with its ref, size, score and the reason it went.
* **Evals**: the latest `ctxproxy eval` results as policy-vs-policy bars (size, facts kept natively, distractors removed).

Data endpoints behind it: `/stats.json`, `/stats/{session}.json`, `/timeline.json?session=`, `/evals.json`, `/explain/{session}`, `/recall/{ref}`.

## The compression engine

```
request ──▶ estimate tokens ──▶ re-apply frozen elisions ──▶ over HIGH_WATER?
                                                                │ no: forward as-is (prefix stable)
                                                                │ yes: COMPACTION EVENT
                                                                ▼
                    policy re-picks the whole elision set with hindsight to get under LOW_WATER
                    (protected: system, user text, tool_use calls, last KEEP_TAIL msgs, recent errors)
                                                                ▼
        newest user message references an elided block? ──▶ append it back at the tail (no bust)
```

Policies (`CTXPROXY_POLICY`): `passthrough` (control), `mask` (oldest tool results first, the literature baseline), `relevance` (default).

Stub left in place of an elided block:

```
[ctxproxy elided r02a3d13dc1d6a6a8c259f5bf: Read src/lib/auth.ts, ~4,212 tokens, 188 lines. If you need the full
content call the MCP tool recall_context("r02a3d13dc1d6a6a8c259f5bf").]
# src/lib/auth.ts
import { cookies } from "next/headers"
  throw new Error("session expired")
export default getCurrentUser
```

## Evaluation harness (`ctxproxy eval`)

Synthetic agent sessions with planted facts ("needles") inside tool results; some are asked about later, some never. Per policy and scenario:

| column | meaning |
|---|---|
| size | final prompt tokens vs uncompressed |
| recall | needed facts present in the request at the turn they are asked |
| kept | same, but without counting auto-restoration (how good the policy is on its own) |
| distractors | read-but-never-needed files removed |
| busts | prompt-cache misses the proxy caused |
| valid | tool_use/tool_result pairing, roles, user text all intact |

Baseline run (2026-09-12, band: compact above 24k tokens down to 16k, `evals/results/baseline-2026-09-12.json`):

| scenario | policy | size | recall | kept | distractors | busts | restores |
|---|---|---|---|---|---|---|---|
| medium (30 turns, 18 files) | mask | 47% | 100% | 100% | 60% | 3 | 0 |
| medium | relevance | 47% | 100% | 100% | 20% | 3 | 0 |
| rereads (6 files read over and over) | mask | 36% | 100% | 100% | 0% | 5 | 1 |
| rereads | relevance | 44% | 100% | 100% | 0% | 4 | 2 |
| long (60 turns, 30 files) | mask | 28% | 100% | 62% | 50% | 12 | 6 |
| long | relevance | 30% | 100% | 62% | **70%** | 11 | 5 |
| repeat-ask (facts needed twice) | mask | 47% | 100% | 60% | 33% | 6 | 9 |
| repeat-ask | relevance | 43% | 100% | **80%** | 33% | 6 | 8 |

Passthrough scores 100% size / 100% recall / 0 busts on every scenario, which is the control that proves the harness itself does not lose facts. Two honest readings of this table: (1) the reversible design (stubs + auto-restore) is what gets recall to 100%; the policies alone (`kept`) do not, which is exactly the silent-failure mode the harness was built to expose; (2) relevance beats masking where the conversation has repeat references (kept 80% vs 60%, fewer restores) and on removing never-needed files in long sessions (70% vs 50%), but not uniformly — on `medium` masking removed more distractors. Without a measured baseline both policies would have looked equally good.

`--judge` additionally asks a real model each question over the compressed context and grades the answer (needs `ANTHROPIC_API_KEY`). `--high/--low` change the band.

## Configuration

See `.env.example`. Defaults: high water 60k tokens, low water 40k, keep last 8 messages, ledger at `~/.ctxproxy/ledger.db`.

Export environment variables before starting the server. For example, `CTXPROXY_EXCLUDE_TOOLS=Read,GetPlan ctxproxy serve` keeps results from those exact tool names intact. Mixed-media tool results stay intact automatically. Protected content and restorations can leave prompts above the target.

Copy recall references exactly as shown. Older numeric references that occur in several sessions require an explicit session ID, e.g. `/recall/r1?session=my-session`. Prefixes for `forget` and `merge` are literal and case-sensitive. Merges roll back if legacy references collide.

By default `ctxproxy eval` writes JSON to `~/.ctxproxy/evals/`. Use `--out` to choose another path. The optional judge requires the dev dependencies and may incur provider charges.

## Layout

```
src/ctxproxy/
  server.py          proxy (streaming passthrough, usage capture, stats endpoints)
  compress/engine.py cache-aware engine (frozen elisions, compaction, restoration, recall)
  compress/relevance.py, policies.py, model.py
  ledger.py          SQLite + the savings model
  tokens.py          calibrated estimator      pricing.py  price table + cost math
  mcp_server.py      recall_context / session_savings / explain_compression / list_elided
  report.py          stats tables, statusline, HTML dashboard
  mock_upstream.py   fake Anthropic API with prefix-cache simulation (tests, demo)
  evals/             harness, scenarios, demo
tests/               pytest suite
docs/RESEARCH.md     literature review with design implications
```
