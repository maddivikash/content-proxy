"""ctxproxy command line."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from rich.console import Console

from . import __version__
from .config import Settings
from .ledger import Ledger
from .report import print_session_detail, print_sessions, render_dashboard, statusline


def cmd_serve(a: argparse.Namespace) -> None:
    import logging
    import uvicorn
    from .server import ProxyApp

    s = Settings()
    if a.port:
        s.port = a.port
    if a.policy:
        s.policy = a.policy
    if a.upstream:
        s.upstream = a.upstream.rstrip("/")
    logging.basicConfig(level=s.log_level.upper(), format="%(asctime)s %(levelname)s %(message)s")
    Console().print(
        f"[bold]ctxproxy {__version__}[/bold] → {s.upstream}\n"
        f"  policy={s.policy} high_water={s.high_water:,} low_water={s.low_water:,} keep_tail={s.keep_tail}\n"
        f"  ledger={s.db_path}\n"
        f"  export ANTHROPIC_BASE_URL=http://{s.host}:{s.port}   dashboard: http://{s.host}:{s.port}/dashboard"
    )
    uvicorn.run(ProxyApp(s).app, host=s.host, port=s.port, log_level="warning")


def cmd_mock(a: argparse.Namespace) -> None:
    import uvicorn
    from .mock_upstream import create_app

    print(f"mock Anthropic upstream on http://127.0.0.1:{a.port}")
    uvicorn.run(create_app(), host="127.0.0.1", port=a.port, log_level="warning")


def cmd_stats(a: argparse.Namespace) -> None:
    ledger = Ledger(Settings().db_path)
    console = Console()
    if a.session:
        sid = ledger.latest_session_id() if a.session == "latest" else a.session
        matches = [s for s in ledger.sessions(500) if sid and s["session_id"].startswith(sid)]
        if not matches:
            console.print(f"[red]no session matching {a.session!r}[/red]")
            sys.exit(1)
        s = matches[0]["session_id"]
        print_session_detail(console, ledger.session_summary(s), ledger.elisions(s), ledger.requests(s))
        return
    if a.json:
        print(json.dumps({"totals": ledger.totals(), "sessions": ledger.sessions()}, indent=1))
        return
    print_sessions(console, ledger.totals(), ledger.sessions())


def cmd_forget(a: argparse.Namespace) -> None:
    n = Ledger(Settings().db_path).forget(a.prefix)
    print(f"removed {n} session(s) matching {a.prefix!r}")


def cmd_merge(a: argparse.Namespace) -> None:
    n = Ledger(Settings().db_path).merge(a.prefix, a.into)
    print(f"merged {n} session(s) matching {a.prefix!r} into {a.into}")


def cmd_label(a: argparse.Namespace) -> None:
    led = Ledger(Settings().db_path)
    sid = led.latest_session_id() if a.session == "latest" else next(
        (s["session_id"] for s in led.sessions(500) if s["session_id"].startswith(a.session)), None)
    if not sid:
        print(f"no session matching {a.session!r}"); sys.exit(1)
    led.label(sid, project=a.project, title=a.title)
    print(f"labelled {sid[:8]}: project={a.project!r} title={a.title!r}")


def cmd_report(a: argparse.Namespace) -> None:
    s = Settings()
    ledger = Ledger(s.db_path)
    out = Path(a.out)
    out.write_text(render_dashboard(ledger.totals(), ledger.sessions(), s))
    print(f"wrote {out}")


def cmd_statusline(_: argparse.Namespace) -> None:
    """Claude Code statusline command: reads its JSON on stdin, prints one line."""
    ledger = Ledger(Settings().db_path)
    sid = None
    try:
        if not sys.stdin.isatty():
            data = json.loads(sys.stdin.read() or "{}")
            sid = data.get("session_id")
    except Exception:  # noqa: BLE001
        sid = None
    summary = ledger.session_summary(sid) if sid else None
    if summary is None:
        latest = ledger.latest_session_id()
        summary = ledger.session_summary(latest) if latest else None
    print(statusline(summary))


def cmd_mcp(a: argparse.Namespace) -> None:
    from .mcp_server import main as mcp_main, standalone
    if a.standalone:
        standalone()
    else:
        mcp_main()


def cmd_mcp_check(_: argparse.Namespace) -> None:
    import asyncio
    from .mcp_check import check
    asyncio.run(check())


def cmd_eval(a: argparse.Namespace) -> None:
    from .evals.harness import run_cli
    run_cli(a)


def cmd_demo(a: argparse.Namespace) -> None:
    from .evals.demo import run_demo
    run_demo(turns=a.turns, policy=a.policy)


def cmd_setup(a: argparse.Namespace) -> None:
    s = Settings()
    exe = Path(sys.argv[0]).resolve()
    print(f"""# 1. Run the proxy (keep it running)
{exe} serve

# 2. Route Claude Code (or any Anthropic SDK client) through it
export ANTHROPIC_BASE_URL=http://{s.host}:{s.port}

# 3. Let the agent recall elided context and ask about its own savings
claude mcp add ctxproxy -- {exe} mcp

# 4. Live savings in the Claude Code status bar: add to ~/.claude/settings.json
{{
  "statusLine": {{ "type": "command", "command": "{exe} statusline" }}
}}

# 5. Watch: {exe} stats   |   http://{s.host}:{s.port}/dashboard""")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="ctxproxy", description="Context-management proxy for agentic coding tools")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("serve", help="run the proxy"); sp.add_argument("--port", type=int); sp.add_argument("--policy")
    sp.add_argument("--upstream"); sp.set_defaults(fn=cmd_serve)
    sp = sub.add_parser("mock-upstream", help="run a fake Anthropic API for offline demos"); sp.add_argument("--port", type=int, default=8790); sp.set_defaults(fn=cmd_mock)
    sp = sub.add_parser("stats", help="per-session savings from the ledger"); sp.add_argument("--session", help="session id prefix or 'latest'"); sp.add_argument("--json", action="store_true"); sp.set_defaults(fn=cmd_stats)
    sp = sub.add_parser("forget", help="delete sessions from the ledger by id prefix (e.g. demo-, anon-)"); sp.add_argument("prefix"); sp.set_defaults(fn=cmd_forget)
    sp = sub.add_parser("merge", help="re-attribute sessions matching a prefix into another session id"); sp.add_argument("prefix"); sp.add_argument("into"); sp.set_defaults(fn=cmd_merge)
    sp = sub.add_parser("label", help="set a session's project and/or title by hand"); sp.add_argument("session", help="id prefix or 'latest'"); sp.add_argument("--project"); sp.add_argument("--title"); sp.set_defaults(fn=cmd_label)
    sp = sub.add_parser("report", help="write the HTML dashboard to a file"); sp.add_argument("--out", default="ctxproxy-report.html"); sp.set_defaults(fn=cmd_report)
    sp = sub.add_parser("statusline", help="one-line summary for the Claude Code status bar"); sp.set_defaults(fn=cmd_statusline)
    sp = sub.add_parser("mcp", help="run the MCP server (stdio)")
    sp.add_argument("--standalone", action="store_true", help="only local text tools, no proxy access")
    sp.set_defaults(fn=cmd_mcp)
    sub.add_parser("mcp-check", help="verify the installed local MCP server").set_defaults(fn=cmd_mcp_check)
    sp = sub.add_parser("eval", help="run the evaluation harness"); sp.add_argument("--policy", action="append", help="policy to evaluate (repeatable; default all)")
    sp.add_argument("--scenarios", default="all"); sp.add_argument("--judge", action="store_true", help="also ask a real model the needle questions (needs API key)")
    sp.add_argument("--high", type=int, default=24_000, help="compact when estimated prompt exceeds this")
    sp.add_argument("--low", type=int, default=16_000, help="...and compress down to this")
    sp.add_argument("--out", help="write JSON results here"); sp.set_defaults(fn=cmd_eval)
    sp = sub.add_parser("demo", help="offline end-to-end demo: mock upstream + proxy + synthetic agent session"); sp.add_argument("--turns", type=int, default=40); sp.add_argument("--policy", default="relevance"); sp.set_defaults(fn=cmd_demo)
    sp = sub.add_parser("setup", help="print the Claude Code wiring (env var, MCP, statusline)"); sp.set_defaults(fn=cmd_setup)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
