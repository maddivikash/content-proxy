"""Offline end-to-end demo: mock upstream + proxy + a synthetic agent session.

Populates the real ledger so `ctxproxy stats`, `ctxproxy statusline` and the
dashboard show numbers without spending a cent.
"""
from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from rich.console import Console  # noqa: E402

from ctxproxy.config import Settings  # noqa: E402
from ctxproxy.ledger import Ledger  # noqa: E402
from ctxproxy.mock_upstream import MockUpstream  # noqa: E402
from ctxproxy.report import print_session_detail, statusline  # noqa: E402
from ctxproxy.server import ProxyApp  # noqa: E402

from .scenarios import build  # noqa: E402


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(app, port: int) -> uvicorn.Server:
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    srv = uvicorn.Server(cfg)
    threading.Thread(target=srv.run, daemon=True).start()
    deadline = time.time() + 10
    while not srv.started and time.time() < deadline:
        time.sleep(0.05)
    return srv


def run_demo(turns: int = 40, policy: str = "relevance") -> None:
    console = Console()
    up_port, px_port = _free_port(), _free_port()
    mock = MockUpstream()
    _serve(mock.app, up_port)
    settings = Settings()
    settings.db_path = settings.db_path.with_name('demo.db')   # never pollute the real ledger
    settings.upstream = f"http://127.0.0.1:{up_port}"
    settings.policy = policy
    settings.high_water, settings.low_water = 24_000, 16_000
    proxy = ProxyApp(settings)
    _serve(proxy.app, px_port)

    sc = build("demo", seed=7, turns=turns, files=max(8, turns // 2), needles_asked=4, distractors=4, repeat_asks=2)
    session = f"demo-{int(time.time())}"
    console.print(f"[bold]demo[/bold] policy={policy} turns={len(sc.requests())} proxy=http://127.0.0.1:{px_port} → mock upstream")

    async def drive() -> None:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{px_port}", timeout=60) as c:
            for i, body in enumerate(sc.requests()):
                body = {**body, "stream": i % 2 == 0}
                async with c.stream("POST", "/v1/messages", json=body,
                                    headers={"x-api-key": "demo", "x-ctxproxy-session": session,
                                             "user-agent": "claude-cli/2.1.269 (demo)"}) as r:
                    async for _ in r.aiter_bytes():
                        pass
                    removed = r.headers.get("x-ctxproxy-tokens-removed")
                    comp = r.headers.get("x-ctxproxy-compaction") == "1"
                console.print(f"  turn {i+1:>3}: removed {removed:>6} tok{'  [yellow]compaction[/yellow]' if comp else ''}")

    asyncio.run(drive())
    time.sleep(0.3)
    ledger = Ledger(settings.db_path)
    s = ledger.session_summary(session)
    print_session_detail(console, s, ledger.elisions(session), ledger.requests(session))
    console.print("\nstatusline → " + statusline(s))
    console.print(f"dashboard  → http://127.0.0.1:{px_port}/dashboard  (this process exits now; run `ctxproxy serve` for a persistent one)")
    console.print(f"MCP recall → GET /recall/r1 returns the original block; try: curl -s http://127.0.0.1:{px_port}/recall/r1 | head -c 300")
    ref = ledger.elisions(session)
    if ref:
        d = ledger.recall(ref[0]["ref"], session)
        console.print(f"\nrecall({ref[0]['ref']}) → {json.dumps(d['original'])[:160]}...")
