# Design notes

## The problem, precisely

An agentic coding session is a loop: the client re-sends the entire history on
every request. Input tokens dominate cost (input:output is often 50–100:1), and
most of the history is stale tool output the model will never look at again.
Two things make naive fixes wrong:

1. **Prompt caching.** Providers bill cached prefix tokens at ~0.1× (0.025× on
   Claude Fable 5.1). Any byte change at position N invalidates everything after
   N. A compressor that rewrites history differently on each request turns
   cheap cached tokens into full-price cache writes and *raises* the bill.
2. **Silent failure.** Dropping the one tool result the model needed produces a
   fluent, wrong answer. Nobody notices until the diff is reviewed.

## Decisions

**Frozen elision set + compaction events.** The engine only changes what it
elides when the estimated prompt crosses `HIGH_WATER`; then it recomputes the
whole set with hindsight to get under `LOW_WATER`, pays one cache write, and
freezes again. Between events, the same block always gets the same stub, so
the compressed prefix is byte-identical to the previous request's. The ledger
verifies this (`prefix_stable`) instead of assuming it.

**Reversible, addressable elision.** Stubs carry a ref id; originals are kept
in memory and in SQLite. The agent gets `recall_context` over MCP. When a new
user message names an identifier or path that lives in an elided block, the
proxy restores that block itself as an addendum to the newest message — the
tail is new bytes anyway, so no prefix bust — and freezes that decision per
message so it replays deterministically.

**Relevance scoring without an LLM.** Recency, rarity-weighted forward
references (an identifier shared by two blocks is a reference; one shared by
forty is boilerplate), overlap with the latest user message, newest-read-per-
path protection, error retention, and a heavy penalty for superseded reads.
Deterministic, ~10 ms per request at 90k tokens.

**Ground-truth accounting.** Token counts come from the provider's `usage`.
Our only estimate is the size of what we removed, and it is (a) calibrated
per model from every response and (b) anchored by `count_tokens` at compaction
events. Dollar savings use the blended rate the session actually paid, and
busts we caused are charged back. The headline can be negative.

## What is deliberately not done

* No LLM summarization pass. The literature says masking matches it on solve
  rate at a fraction of the cost, and summaries hide "stop" signals.
* No rewriting of user text, tool_use inputs, or thinking blocks.
* No reordering of messages (would break the cache and the tool pairing).
* No dependence on the client: Claude Code's own auto-compact still works; the
  ledger attributes client-side history rewrites separately (`busts_client`).

## Threats to validity

* The estimate of removed tokens is approximate between compaction events;
  the `count_tokens` anchor and calibration bound the error but do not remove it.
* Counterfactual pricing assumes removed tokens would have been billed at the
  session's blended rate. In a session with a cold cache this under-claims; in
  a hot one it is close to exact.
* The eval scenarios are synthetic. `--judge` runs a real model; real-session
  replay is the obvious next step (the ledger already stores everything needed).
