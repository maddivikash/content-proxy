"""Run with an installed checkout using python benchmarks/relevance.py."""
import time
import tracemalloc

from ctxproxy.compress.model import Block
from ctxproxy.compress.relevance import score_blocks


def main() -> None:
    blocks = [
        Block(i, 0, "user", "tool_result", {}, "", str(i),
              idents={f"name_{j}" for j in range(i * 20, i * 20 + 22)})
        for i in range(600)
    ]
    tracemalloc.start()
    started = time.perf_counter()
    scores = score_blocks(blocks, set())
    elapsed = time.perf_counter() - started
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    print(f"elapsed={elapsed:.4f}s peak={peak:,} bytes score_sum={sum(s.score for s in scores):.3f}")


if __name__ == "__main__":
    main()
