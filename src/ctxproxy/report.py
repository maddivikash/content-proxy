"""Human-facing views of the ledger: terminal tables, statusline, HTML."""
from __future__ import annotations

import html
import time
from typing import Any

from rich.console import Console
from rich.table import Table


def fmt_tokens(n: float) -> str:
    n = int(n or 0)
    return f"{n/1000:.1f}k" if n >= 1000 else str(n)


def fmt_usd(x: float) -> str:
    return f"${x:,.2f}" if abs(x) >= 0.01 else f"${x:.4f}"


def ago(ts: float) -> str:
    d = max(0, time.time() - (ts or 0))
    for unit, secs in (("d", 86400), ("h", 3600), ("m", 60)):
        if d >= secs:
            return f"{int(d // secs)}{unit} ago"
    return f"{int(d)}s ago"


def statusline(summary: dict[str, Any] | None) -> str:
    """One line for the Claude Code status bar. Honest when nothing is saved yet."""
    if not summary or not summary.get("requests"):
        return "ctxproxy: no traffic yet"
    pct = summary["savings_pct"]
    cache = 100 * summary["cache_hit_ratio"]
    arrow = "▼" if summary["net_saved"] >= 0 else "▲"
    return (
        f"ctxproxy {arrow}{pct:.0f}% ctx · saved {fmt_tokens(summary['tokens_removed'])} tok · "
        f"net {fmt_usd(summary['net_saved'])} · cache {cache:.0f}% · {int(summary['requests'])} req"
    )


def print_sessions(console: Console, totals: dict[str, Any], sessions: list[dict[str, Any]]) -> None:
    if console.width < 150:
        console = Console(width=150)
    t = Table(title="ctxproxy sessions", show_lines=False, pad_edge=False)
    for col, just in (("project", "left"), ("session", "left"), ("model", "left"), ("req", "right"),
                      ("prompt tok", "right"), ("removed", "right"), ("saved %", "right"),
                      ("cache hit", "right"), ("compactions", "right"), ("busts ours/client", "right"),
                      ("gross $", "right"), ("penalty $", "right"), ("net $", "right"), ("last seen", "right")):
        t.add_column(col, justify=just)
    for s in sessions:
        t.add_row(
            (s.get("project") or (s.get("client") or "")[:18]), s["session_id"][:8], (s.get("model") or "")[:18], str(int(s["requests"])),
            fmt_tokens(s["prompt_tokens"]), fmt_tokens(s["tokens_removed"]), f"{s['savings_pct']:.1f}%",
            f"{100*s['cache_hit_ratio']:.0f}%", str(int(s["compactions"])),
            f"{int(s['busts_ours'])}/{int(s['busts_client'])}", fmt_usd(s["gross_saved"]),
            fmt_usd(s["penalty"]), fmt_usd(s["net_saved"]), ago(s["last_seen"]),
        )
    console.print(t)
    if totals.get("requests"):
        console.print(
            f"[bold]All sessions[/bold]: {int(totals['requests'])} requests · billed prompt "
            f"{fmt_tokens(totals['prompt_tokens'])} tok · removed {fmt_tokens(totals['tokens_removed'])} tok "
            f"({totals['savings_pct']:.1f}%) · cache hit {100*totals['cache_hit_ratio']:.0f}% · "
            f"spent {fmt_usd(totals['cost_total'])} · net saved [green]{fmt_usd(totals['net_saved'])}[/green]"
        )


def print_session_detail(console: Console, summary: dict[str, Any], elisions: list[dict[str, Any]],
                         requests: list[dict[str, Any]]) -> None:
    console.print(f"[bold]{summary.get('project') or 'Session'}[/bold] {summary['session_id'][:8]}  ({summary.get('client') or '?'} · {summary.get('model') or '?'} · policy {summary.get('policy') or '?'})")
    if summary.get("title"):
        console.print(f"  “{summary['title']}”")
    console.print(
        f"  billed prompt {fmt_tokens(summary['prompt_tokens'])} tok vs baseline {fmt_tokens(summary['baseline_prompt_tokens'])} "
        f"→ removed {fmt_tokens(summary['tokens_removed'])} ({summary['savings_pct']:.1f}%)\n"
        f"  cache hit {100*summary['cache_hit_ratio']:.0f}% · compactions {int(summary['compactions'])} · restores {int(summary.get('restores', 0))} · "
        f"prefix busts ours {int(summary['busts_ours'])} / client {int(summary['busts_client'])} · "
        f"avg compress {summary['avg_compress_ms']:.1f} ms\n"
        f"  spent {fmt_usd(summary['cost_total'])} · gross saved {fmt_usd(summary['gross_saved'])} · "
        f"penalty {fmt_usd(summary['penalty'])} · [green]net {fmt_usd(summary['net_saved'])}[/green]"
    )
    if elisions:
        t = Table(title=f"Elided blocks ({len(elisions)})")
        for c in ("ref", "kind", "tool", "path", "~tok", "score", "why"):
            t.add_column(c, justify="right" if c in ("~tok", "score") else "left")
        for e in elisions[:60]:
            t.add_row(e["ref"], e["kind"], e.get("tool_name") or "", (e.get("path") or "")[-40:],
                      str(e["est_tokens"]), f"{e['score']:.2f}", "; ".join(e["reasons"])[:60])
        console.print(t)
    if requests:
        t = Table(title="Recent requests (newest first)")
        for c in ("when", "prompt tok", "removed", "cache read", "cache write", "out", "compaction", "prefix", "net $"):
            t.add_column(c, justify="right")
        for r in requests[:20]:
            prompt = r["input_tokens"] + r["cache_read"] + r["cache_write"]
            t.add_row(ago(r["ts"]), fmt_tokens(prompt), fmt_tokens(r["exact_removed"] or r["tokens_removed"]),
                      fmt_tokens(r["cache_read"]), fmt_tokens(r["cache_write"]), str(r["output_tokens"]),
                      "yes" if r["compaction"] else "", _prefix_label(r), fmt_usd(r["net_saved"]))
        console.print(t)


def _prefix_label(r: dict[str, Any]) -> str:
    if r["prefix_stable"] is None:
        return "first"
    if r["prefix_stable"]:
        return "stable"
    return "bust (client)" if r["client_prefix_stable"] == 0 else "bust (ours)"


def render_dashboard(totals: dict[str, Any], sessions: list[dict[str, Any]], settings: Any) -> str:
    rows = "".join(
        "<tr>"
        f"<td><code>{html.escape(s['session_id'][:16])}</code></td><td>{html.escape((s.get('client') or '')[:24])}</td>"
        f"<td>{html.escape(s.get('model') or '')}</td><td class=n>{int(s['requests'])}</td>"
        f"<td class=n>{fmt_tokens(s['prompt_tokens'])}</td><td class=n>{fmt_tokens(s['tokens_removed'])}</td>"
        f"<td class=n>{s['savings_pct']:.1f}%</td><td class=n>{100*s['cache_hit_ratio']:.0f}%</td>"
        f"<td class=n>{int(s['compactions'])}</td><td class=n>{int(s['busts_ours'])}/{int(s['busts_client'])}</td>"
        f"<td class=n>{fmt_usd(s['net_saved'])}</td><td class=n>{ago(s['last_seen'])}</td></tr>"
        for s in sessions
    ) or "<tr><td colspan=12 class=empty>No traffic yet. Point <code>ANTHROPIC_BASE_URL</code> at this proxy.</td></tr>"
    tiles = [
        ("Net saved", fmt_usd(totals.get("net_saved", 0))),
        ("Tokens removed", fmt_tokens(totals.get("tokens_removed", 0))),
        ("Context reduction", f"{totals.get('savings_pct', 0):.1f}%"),
        ("Cache hit ratio", f"{100*totals.get('cache_hit_ratio', 0):.0f}%"),
        ("Requests", str(int(totals.get("requests", 0)))),
        ("Spent", fmt_usd(totals.get("cost_total", 0))),
    ]
    tile_html = "".join(f"<div class=tile><div class=k>{k}</div><div class=v>{v}</div></div>" for k, v in tiles)
    return f"""<!doctype html><html><head><meta charset=utf-8><title>ctxproxy</title>
<meta http-equiv=refresh content=5>
<style>
:root{{--fg:#111;--bg:#fff;--mut:#666;--line:#e5e5e5;--ok:#137333}}
@media(prefers-color-scheme:dark){{:root{{--fg:#eee;--bg:#111;--mut:#999;--line:#333;--ok:#6cc47c}}}}
body{{font:14px/1.5 system-ui,sans-serif;color:var(--fg);background:var(--bg);margin:0;padding:24px;max-width:1100px;margin-inline:auto}}
h1{{font-size:20px;margin:0 0 4px}} .sub{{color:var(--mut);margin-bottom:20px}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:24px}}
.tile{{border:1px solid var(--line);border-radius:8px;padding:12px}} .k{{color:var(--mut);font-size:12px}} .v{{font-size:22px;font-variant-numeric:tabular-nums}}
table{{border-collapse:collapse;width:100%}} th,td{{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}}
td.n,th.n{{text-align:right;font-variant-numeric:tabular-nums}} .wrap{{overflow-x:auto}} .empty{{color:var(--mut);text-align:center;padding:32px}}
.note{{color:var(--mut);font-size:12px;margin-top:16px}}
</style></head><body>
<h1>ctxproxy</h1><div class=sub>policy <b>{html.escape(settings.policy)}</b> · high water {settings.high_water:,} · low water {settings.low_water:,} · upstream {html.escape(settings.upstream)}</div>
<div class=tiles>{tile_html}</div>
<div class=wrap><table><thead><tr><th>session</th><th>client</th><th>model</th><th class=n>req</th><th class=n>billed prompt</th><th class=n>removed</th><th class=n>saved</th><th class=n>cache hit</th><th class=n>compactions</th><th class=n>busts ours/client</th><th class=n>net $</th><th class=n>last seen</th></tr></thead><tbody>{rows}</tbody></table></div>
<p class=note>Billed prompt tokens come from the provider's <code>usage</code>. "Removed" is the estimated size of elided content (anchored with <code>count_tokens</code> at compaction events). Net $ = removed tokens priced at the session's blended cached/uncached rate, minus cache-write penalties for prefix busts the proxy caused.</p>
</body></html>"""
