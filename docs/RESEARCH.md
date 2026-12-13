# Context Compression for a Streaming LLM Proxy — Literature Review

Research to inform a local proxy that sits between an agentic coding tool (Claude Code, Cursor, Codex CLI) and the LLM API, intercepts streaming requests, compresses conversation context by relevance, and measures per-session token/cost savings.

All sources below were fetched and verified live (WebSearch + WebFetch) on 2026-09-12. Each entry gives exact title, authors/org, year, URL, a summary of the finding, and a design implication for the proxy.

---

### 1. LLMLingua: Compressing Prompts for Accelerated Inference of Large Language Models
**Authors/Org:** Huiqiang Jiang, Qianhui Wu, Chin-Yew Lin, Yuqing Yang, Lili Qiu (Microsoft Research)
**Year:** 2023 (EMNLP 2023), arXiv:2310.05736
**URL:** https://arxiv.org/abs/2310.05736 (verified reachable)

Introduces a coarse-to-fine prompt compression pipeline: a budget controller allocates different compression ratios to instruction/demonstration/question segments, a token-level iterative algorithm uses a small LM's perplexity to drop low-information tokens while preserving dependencies, and instruction tuning aligns the small LM's token distribution with the target LLM. Achieves up to 20x compression with only ~1.5 point performance drop across GSM8K, BBH, ShareGPT, and Arxiv-March23.
**Design implication:** A cheap local "referee" model can score token/segment importance far faster than the target LLM, letting the proxy compress asymmetrically — squeezing boilerplate hard while leaving the live question/instruction nearly untouched.

---

### 2. LongLLMLingua: Accelerating and Enhancing LLMs in Long Context Scenarios via Prompt Compression
**Authors/Org:** Huiqiang Jiang, Qianhui Wu, Xufang Luo, Dongsheng Li, Chin-Yew Lin, Yuqing Yang, Lili Qiu (Microsoft Research)
**Year:** 2023/2024 (ACL 2024), arXiv:2310.06839
**URL:** https://arxiv.org/abs/2310.06839 (verified reachable)

Extends LLMLingua with question-aware coarse- and fine-grained compression plus document reordering, using contrastive perplexity between tokens and the question to concentrate key information and counteract positional bias. Reports up to 21.4% accuracy improvement on NaturalQuestions with ~4x fewer tokens, up to 94.0% cost reduction on LooGLE, and 1.4x–2.6x end-to-end latency speedups on ~10k-token prompts.
**Design implication:** Compression should be query/task-aware, not generic — the proxy should re-rank and reorder retained context chunks relative to the current turn's intent, not just truncate oldest-first.

---

### 3. Compressing Context to Enhance Inference Efficiency of Large Language Models ("Selective Context")
**Authors/Org:** Yucheng Li, Bo Dong, Chenghua Lin, Frank Guerin
**Year:** 2023 (EMNLP 2023), arXiv:2310.06201
**URL:** https://arxiv.org/abs/2310.06201 (verified reachable)

Uses self-information from a base LM to identify and prune redundant lexical units (tokens/phrases/sentences) before the prompt reaches the target model. Achieves ~50% context/token reduction, 36% memory reduction, and 32% latency reduction, with only 0.023 BERTScore and 0.038 faithfulness degradation across arXiv, news, and long-conversation data.
**Design implication:** Self-information/perplexity-based pruning is model-agnostic and doesn't require training a custom compressor — a reasonable first implementation for the proxy's compression pass before investing in a learned compressor.

---

### 4. RECOMP: Improving Retrieval-Augmented LMs with Compression and Selective Augmentation
**Authors/Org:** Fangyuan Xu, Weijia Shi, Eunsol Choi
**Year:** 2023, arXiv:2310.04408
**URL:** https://arxiv.org/abs/2310.04408 (verified reachable)

Proposes compressing retrieved documents into extractive or abstractive summaries before insertion into the prompt, rather than pruning tokens in place; the compressor can also emit an empty string when a document is irrelevant ("selective augmentation"). Reaches compression rates as low as 6% of original size with minimal task-performance loss, and compressors trained for one LM transfer to others.
**Design implication:** For tool-output/file-content blocks (the coding-agent analogue of "retrieved documents"), summarize-or-drop is a better primitive than token-level pruning — and a relevance gate that can discard an entire block (e.g., an old failed `grep` output) is cheap to add and high value.

---

### 5. Lost in the Middle: How Language Models Use Long Contexts
**Authors/Org:** Nelson F. Liu, Kevin Lin, John Hewitt, Ashwin Paranjape, Michele Bevilacqua, Fabio Petroni, Percy Liang (Stanford / others)
**Year:** 2023 (TACL), arXiv:2307.03172
**URL:** https://arxiv.org/abs/2307.03172 (verified reachable)

Shows that LM performance on multi-document QA and key-value retrieval is highest when relevant information sits at the very start or end of the context, and degrades substantially when it's buried in the middle — even for models built for long context. This holds regardless of raw context-window size.
**Design implication:** When the proxy reassembles compressed context, it should place the highest-relevance retained chunks (system rules, current file, most recent tool result) at the prompt's start or end, not bury them in the middle of a long compressed block — and this positional effect should be a factor the eval harness controls for, not just token count.

---

### 6. MemGPT: Towards LLMs as Operating Systems
**Authors/Org:** Charles Packer, Sarah Wooders, Kevin Lin, Vivian Fang, Shishir G. Patil, Ion Stoica, Joseph E. Gonzalez (UC Berkeley)
**Year:** 2023 (rev. 2024), arXiv:2310.08560
**URL:** https://arxiv.org/abs/2310.08560 (verified reachable)

Proposes "virtual context management" modeled on OS memory hierarchies: an LLM-based agent moves data between a small in-context working set and larger external storage tiers via self-directed function calls, giving the illusion of unbounded context. Demonstrated on document analysis exceeding native context and on multi-session conversations requiring persistent memory.
**Design implication:** The proxy can implement an explicit "paging" tier — evict low-relevance turns/files to an addressable external store (disk/SQLite) with a pointer left in-context, and let the agent (or the proxy itself) page them back in on demand rather than permanently discarding them.

---

### 7. The Complexity Trap: Simple Observation Masking Is as Efficient as LLM Summarization for Agent Context Management
**Authors/Org:** Tobias Lindenbauer, Igor Slinko, Ludwig Felder, Egor Bogomolov, Yaroslav Zharov (JetBrains Research); presented at the DL4Code workshop, NeurIPS 2025
**Year:** 2025, arXiv:2508.21433 (v1 Aug 29 2025; v3 Oct 27 2025)
**URL:** https://arxiv.org/abs/2508.21433 (verified reachable)

Systematically compares deterministic observation masking against LLM-based summarization for context management inside SWE-agent on SWE-bench Verified, across five model configurations, with a generalization check on OpenHands. Simple masking of stale tool observations cuts cost by ~52.7% (~50% headline) relative to an unmodified agent while matching or beating summarization's solve rate; LLM summarization produced 13–15% longer trajectories because summarized outputs obscured "stop" signals (e.g., a passing test suite got glossed over). A hybrid of masking + summarization cuts cost a further 7–11% versus either alone.
**Design implication:** This is the single most directly applicable paper — it argues the proxy's default compression strategy for tool/observation history should be cheap deterministic masking (hide/collapse stale observations) rather than an LLM summarization call, reserving summarization (if used at all) for a hybrid pass, and the eval harness must measure task solve-rate and trajectory length, not just token count, since summarization can silently prolong agent loops.

---

### 8. Effective context engineering for AI agents
**Authors/Org:** Anthropic (engineering blog)
**Year:** 2025 (Sept 29, 2025)
**URL:** https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents (verified reachable)

Frames context as a finite resource with an "attention budget" that degrades as more tokens are added, and recommends finding "the smallest set of high-signal tokens that maximize the likelihood of the desired outcome." Concrete techniques: compaction (summarize history near the context limit, discarding redundant tool outputs while preserving decisions/architecture), structured note-taking/external memory (e.g., an agent-maintained to-do file) for coherence across long tasks, and sub-agent architectures where specialized agents return condensed (1,000–2,000 token) summaries to a lead agent instead of full transcripts.
**Design implication:** The proxy should treat "compaction" and "just-in-time retrieval via external notes" as first-class, complementary strategies (not just token pruning), and should expose a hook for sub-agent-style context isolation (summarize-then-return) for tool-heavy sub-tasks like large repo searches.

---

### 9. Context editing and the memory tool (Claude Developer Platform)
**Authors/Org:** Anthropic
**Year:** 2025 (Sept 29, 2025)
**URL:** https://www.claude.com/blog/context-management (verified reachable)

Announces two server/client-side features: context editing, which automatically clears stale tool calls/results from the context window as it approaches the token limit (applied after prompt-cache lookup, before token counting), and a memory tool, a file-based store Claude can read/write across conversations. Reports 29% task performance improvement from context editing alone, 39% combined with the memory tool, and 84% token-consumption reduction in a 100-turn web-search evaluation, with tasks that previously failed on context limits now completing.
**Design implication:** Confirms context editing (evict, don't just compress) and persistent external memory are complementary and independently measurable levers — the proxy's eval harness should report each lever's marginal effect separately, mirroring Anthropic's own ablation (editing alone vs. editing + memory).

---

### 10. Prompt caching — Claude API docs
**Authors/Org:** Anthropic (official platform documentation)
**Year:** 2025–2026 (current docs, accessed 2026-09-12)
**URL:** https://platform.claude.com/docs/en/build-with-claude/prompt-caching (verified reachable)

Documents the mechanics the proxy must respect to avoid destroying cache economics: caching is prefix-based (a cumulative hash up to a `cache_control` breakpoint, with a bounded ~20-block lookback for near-misses); a cache write costs 1.25x base input price at a 5-minute TTL or 2x at a 1-hour TTL, while a cache read/hit costs only 0.1x base input price (0.025x on some newer models); and invalidation cascades — changing tool definitions invalidates the entire cache (tools→system→messages), while changes further down the request (tool_choice, images) invalidate only messages. The TTL clock resets on every cache read.
**Design implication:** Any compression the proxy performs must happen *before* the cache-eligible prefix or be applied consistently and deterministically to it — rewriting/reordering already-cached tokens on every turn (e.g., non-deterministic summarization) forces a full cache miss and can make "compression" net more expensive than sending the original, uncompressed prefix. The proxy should track and report cache-hit-token ratio as a first-class metric, not just raw token count.

---

### 11. Context Engineering for AI Agents: Lessons from Building Manus
**Authors/Org:** Yichao "Peak" Ji (Manus)
**Year:** 2025
**URL:** https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus (verified reachable)

Argues that KV-cache hit rate is "the single most important metric for a production-stage AI agent" because agentic loops have a very high input:output token ratio (~100:1 in Manus's case), so most cost/latency comes from reprocessing context, not generation; with Claude Sonnet, cached tokens cost 10x less than uncached ($0.30 vs $3/MTok in their example). Recommends: keep prompt prefixes byte-stable (no timestamps in system prompts), make context strictly append-only with deterministic serialization, mask tool availability via logits rather than adding/removing tool definitions mid-task, use the file system as unlimited/persistent external memory with reversible compression (keep a path/URL, drop the content, restore on demand), and preserve error traces in-context rather than hiding failures (this improves the model's recovery behavior).
**Design implication:** This is the clearest practitioner-level argument that the proxy's primary optimization target should be KV-cache hit rate, not token count alone — every compression decision (what to drop, reorder, or summarize) should be evaluated for its effect on cache-prefix stability, and reversible compression (pointer-out, restore-on-demand) should be preferred over destructive summarization.

---

### 12. Explore the context window / prompt caching — Claude Code docs
**Authors/Org:** Anthropic (Claude Code documentation)
**Year:** 2025–2026 (current docs, accessed 2026-09-12)
**URL:** https://code.claude.com/docs/en/context-window (verified reachable; interactive doc — content confirmed via fetch)

Documents what fills Claude Code's context window automatically (system prompt, auto-loaded memory files, environment info, deferred MCP tool schemas, etc.) and how the session's effective window is managed as it fills — Claude Code auto-compacts by summarizing older conversation history into a structured summary (preserving user intent, technical decisions, file changes, and pending tasks) once usage nears the window limit, rather than failing the session. Corroborating sources (ClaudeLog, DeepWiki) describe the trigger as roughly 98% of the effective window and note environment-variable overrides for the threshold and window size.
**Design implication:** A drop-in proxy sitting in front of a coding agent needs to either cooperate with or pre-empt the client's own auto-compact (which is itself a summarization event that invalidates cache) — the eval harness should distinguish tokens saved by the proxy's compression from tokens the client's own auto-compact would have saved anyway, to avoid double-counting savings.

---

## Top 8 design principles supported by the literature

- **Prefer deterministic eviction/masking over LLM summarization as the default compression path for tool/observation history** — it's cheaper, faster, and empirically matches or beats summarization on task success while avoiding summarization-induced trajectory elongation (7).
- **Optimize for KV-cache hit rate, not raw token count, as the primary cost/latency metric** — with high input:output ratios typical of coding agents, cache reuse dominates economics far more than shaving a few percent of tokens off an uncached prompt (11, 10).
- **Never rewrite or reorder the cache-eligible prefix non-deterministically** — any compression must be applied consistently (same input → same compressed output) and positioned so it doesn't sit ahead of tokens that need to stay cache-stable, or compression will cause net-negative cost via forced cache misses (10, 11).
- **Make compression reversible where possible** — replace large tool outputs/file contents with a pointer (path, hash, or ID) that can be restored on demand instead of permanently deleting information, echoing MemGPT's paging model and Manus's file-system-as-memory pattern (6, 11).
- **Compress/rank by relevance to the current task or query, not by recency or position alone** — question-aware reranking measurably beats naive truncation, and self-information/perplexity-based pruning is a viable model-agnostic first pass (2, 3, 1).
- **Counteract positional bias when reassembling compressed context** — place the highest-relevance retained material at the start or end of the prompt, since mid-context placement measurably degrades model performance regardless of how well the content was selected (5).
- **Isolate heavy sub-tasks (e.g., large repo search) behind a summarizing sub-agent boundary** so only a condensed result (roughly 1,000–2,000 tokens) re-enters the main context, rather than letting raw tool output accumulate in the primary thread (8, 4).
- **Measure savings honestly, per completed task and net of what the client would already do** — report cache-hit-token ratio and cost/tokens-per-solved-task (or per-100-turn eval) rather than per-request token deltas, and separate the proxy's contribution from the agent's own auto-compact/context-editing behavior to avoid double-counting (10, 9, 12, 7).

## From research to regression tests

| Evidence | Implementation and check |
| --- | --- |
| [The Complexity Trap](https://arxiv.org/abs/2508.21433) compares observation masking and summarization on agent tasks. | Keep the inexpensive oldest-first mask as a baseline. Run each policy on the same five histories, including repeated reads. |
| [MemGPT](https://arxiv.org/abs/2310.08560) explores moving context between memory tiers. | Store originals behind stable references. Test two sessions with the same history, a fresh engine, and ambiguous numeric references from older ledgers. |
| [Lost in the Middle](https://arxiv.org/abs/2307.03172) reports sensitivity to where information appears in long inputs. | Preserve recent turns and append relevant recalled text to the current question. Test prefix stability and the exact restored value on later turns. |

[Claude context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing) supports retaining named tools. [OpenCode DCP](https://github.com/p4r4d0xb0x/opencode-dcp) also exposes protected tools. In ctxproxy, set `CTXPROXY_EXCLUDE_TOOLS` to preserve selected results in place. These are design comparisons, with no implication that either project runs ctxproxy.

The offline harness checks whether a requested literal remains in the prompt. It cannot tell whether a model uses that fact correctly. Use held-out coding tasks and provider usage records before drawing conclusions about accuracy or actual bills.

### Offline check on Python 3.14.6

The [five-scenario run](../evals/results/baseline-2026-12-13.json) used the default 24k/16k evaluation thresholds. All 15 rows passed structural validation. In the long scenario, relevance kept 31.2% of the original estimated tokens, with 5 of 8 requested facts present natively and all 8 present after restoration. Masking used a slightly smaller prompt but changed the prefix 14 times versus 12 for relevance. The small scenario stayed below the trigger for every policy.

Run `python benchmarks/relevance.py` against each installed revision to isolate scoring on 600 blocks with overlapping identifiers. A local run measured about 172 MB of peak traced allocations at commit `0818092` and 1 MB with the last-occurrence index. Both score sums were 359.7. This measures Python allocations during scoring only. It excludes block construction, proxy state, SQLite and network activity.
