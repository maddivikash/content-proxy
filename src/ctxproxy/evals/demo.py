"""Offline demo with in-process HTTP and a dedicated demo ledger."""
from __future__ import annotations

import asyncio
import json
import time

import httpx
from rich.console import Console

from ctxproxy.config import Settings
from ctxproxy.mock_upstream import MockUpstream
from ctxproxy.report import print_session_detail, statusline
from ctxproxy.server import ProxyApp

from .scenarios import build


def run_demo(turns: int = 40, policy: str = "relevance") -> None:
    console = Console()
    mock = MockUpstream()
    settings = Settings(upstream="http://mock", record_dir=None)
    settings.db_path = settings.db_path.with_name("demo.db")
    settings.policy = policy
    settings.high_water, settings.low_water = 24_000, 16_000
    proxy = ProxyApp(settings, transport=httpx.ASGITransport(app=mock.app))

    sc = build("demo", seed=7, turns=turns, files=max(8, turns // 2), needles_asked=4, distractors=4, repeat_asks=2)
    session = f"demo-{int(time.time())}"
    console.print(f"[bold]demo[/bold] policy={policy} turns={len(sc.requests())} (in-process mock upstream)")

    async def drive() -> None:
        async with proxy.client, httpx.AsyncClient(
            base_url="http://proxy", transport=httpx.ASGITransport(app=proxy.app)
        ) as c:
            for i, body in enumerate(sc.requests()):
                body = {**body, "stream": i % 2 == 0}
                async with c.stream("POST", "/v1/messages", json=body,
                                    headers={"x-api-key": "demo", "x-ctxproxy-session": session,
                                             "user-agent": "claude-cli/2.1.269 (demo)"}) as r:
                    r.raise_for_status()
                    async for _ in r.aiter_bytes():
                        pass
                    removed = r.headers.get("x-ctxproxy-tokens-removed")
                    comp = r.headers.get("x-ctxproxy-compaction") == "1"
                console.print(f"  turn {i+1:>3}: removed {removed:>6} tok{'  [yellow]compaction[/yellow]' if comp else ''}")

    asyncio.run(drive())
    ledger = proxy.ledger
    s = ledger.session_summary(session)
    print_session_detail(console, s, ledger.elisions(session), ledger.requests(session))
    console.print("\nstatusline → " + statusline(s))
    console.print(f"Demo ledger → {settings.db_path}")
    ref = ledger.elisions(session)
    if ref:
        d = ledger.recall(ref[0]["ref"], session)
        console.print(f"\nrecall({ref[0]['ref']}) → {json.dumps(d['original'])[:160]}...")
