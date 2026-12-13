"""The proxy. Point ANTHROPIC_BASE_URL at it; nothing else changes.

    POST /v1/messages            -> compress, forward (stream or not), record
    ANY  /v1/*                   -> transparent passthrough (count_tokens, models, ...)
    GET  /stats.json, /stats/{session}.json, /dashboard, /explain/{session}, /recall/{ref}, /health
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import time
import tempfile
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from . import __version__
from .compress import CompressionEngine, CompressionResult
from .attribution import labels
from .config import Settings
from .ledger import Ledger, RequestRecord
from .pricing import Usage
from .report import render_dashboard
from .tokens import TokenEstimator, text_of

log = logging.getLogger("ctxproxy")
_SESSION_RE = re.compile(r"session_([0-9a-fA-F-]{8,})")
_HOP_HEADERS = {"host", "content-length", "transfer-encoding", "connection", "accept-encoding", "keep-alive"}
_AUTH_HEADERS = ("x-api-key", "authorization", "anthropic-version", "anthropic-beta")


class ProxyApp:
    def __init__(self, settings: Settings | None = None, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings or Settings()
        self.ledger = Ledger(self.settings.db_path)
        self.estimator = TokenEstimator(self.ledger.load_calibration())
        self.engine = CompressionEngine(
            self.estimator, self.settings.policy, self.settings.high_water,
            self.settings.low_water, self.settings.keep_tail, exclude_tools=self.settings.exclude_tools,
        )
        self.client = httpx.AsyncClient(transport=transport, base_url=self.settings.upstream, timeout=httpx.Timeout(600.0, connect=15.0))
        self.exact_scale: dict[str, float] = {}     # session -> exact/estimated ratio for removed tokens
        self.app = Starlette(
            routes=[
                Route("/health", self.health),
                Route("/stats.json", self.stats),
                Route("/stats/{session_id}.json", self.session_stats),
                Route("/explain/{session_id}", self.explain),
                Route("/timeline.json", self.timeline),
                Route("/evals.json", self.evals),
                Route("/recall/{ref}", self.recall),
                Route("/dashboard", self.dashboard),
                Route("/", self.dashboard),
                Route("/v1/messages", self.messages, methods=["POST"]),
                Route("/{path:path}", self.passthrough, methods=["GET", "POST", "PUT", "DELETE", "PATCH"]),
            ],
            lifespan=self._lifespan,
        )

    @contextlib.asynccontextmanager
    async def _lifespan(self, _: Starlette):
        try:
            yield
        finally:
            await self.client.aclose()

    # ------------------------------------------------------------- observability
    async def health(self, _: Request) -> Response:
        return JSONResponse({"ok": True, "upstream": self.settings.upstream, "policy": self.settings.policy})

    async def stats(self, _: Request) -> Response:
        return JSONResponse({"totals": self.ledger.totals(), "sessions": self.ledger.sessions()})

    async def session_stats(self, request: Request) -> Response:
        sid = request.path_params["session_id"]
        summary = self.ledger.session_summary(sid)
        if not summary:
            return JSONResponse({"error": "unknown session"}, status_code=404)
        return JSONResponse({"summary": summary, "elisions": self.ledger.elisions(sid),
                             "requests": self.ledger.requests(sid, 50)})

    async def explain(self, request: Request) -> Response:
        sid = request.path_params["session_id"]
        if sid == "latest":
            sid = self.ledger.latest_session_id() or ""
        st = self.engine.sessions.get(sid)
        if not st:
            return JSONResponse({"error": "no in-memory state for session", "session_id": sid}, status_code=404)
        return JSONResponse({"session_id": sid, **st.last_explanation})

    async def recall(self, request: Request) -> Response:
        ref = request.path_params["ref"]
        sid = request.query_params.get("session")
        e = self.engine.recall(sid or "", ref)
        if e:
            return JSONResponse({"ref": ref, "kind": e.kind, "tool_name": e.tool_name, "path": e.path,
                                 "content": e.original})
        row = self.ledger.recall(ref, sid)
        if row:
            return JSONResponse({"ref": ref, "kind": row["kind"], "tool_name": row["tool_name"],
                                 "path": row["path"], "content": row["original"]})
        return JSONResponse({"error": f"unknown ref {ref}"}, status_code=404)

    async def timeline(self, request: Request) -> Response:
        sid = request.query_params.get("session") or None
        try:
            limit = int(request.query_params.get("limit", "3000"))
            if limit < 1:
                raise ValueError
        except ValueError:
            return JSONResponse({"error": "limit must be a positive integer"}, status_code=400)
        limit = min(limit, 5000)
        return JSONResponse({"rows": self.ledger.timeline(sid, limit)})

    async def evals(self, _: Request) -> Response:
        """Latest evaluation results, so the dashboard can show the policy comparison."""
        candidates = [Path(__file__).resolve().parents[2] / "evals" / "results", Path.home() / ".ctxproxy" / "evals"]
        files = sorted((f for d in candidates if d.is_dir() for f in d.glob("*.json")), key=lambda f: f.stat().st_mtime)
        if not files:
            return JSONResponse({"file": None, "results": []})
        try:
            return JSONResponse({"file": files[-1].name, "results": json.loads(files[-1].read_text())})
        except Exception:  # noqa: BLE001
            return JSONResponse({"file": files[-1].name, "results": []})

    async def dashboard(self, request: Request) -> Response:
        if request.query_params.get("static") == "1":
            return HTMLResponse(render_dashboard(self.ledger.totals(), self.ledger.sessions(), self.settings))
        page = Path(__file__).with_name("static") / "dashboard.html"
        html = page.read_text(encoding="utf-8")
        cfg = {"policy": self.settings.policy, "high_water": self.settings.high_water,
               "low_water": self.settings.low_water, "upstream": self.settings.upstream, "version": __version__}
        return HTMLResponse(html.replace("__CTXPROXY_CONFIG__", json.dumps(cfg)))

    # ---------------------------------------------------------------- the proxy
    async def passthrough(self, request: Request) -> Response:
        body = await request.body()
        up = await self.client.request(request.method, "/" + request.path_params["path"],
                                       content=body, headers=_fwd_headers(request), params=request.query_params.multi_items())
        return Response(up.content, status_code=up.status_code, headers=_resp_headers(up))

    async def messages(self, request: Request) -> Response:
        raw = await request.body()
        params = request.query_params.multi_items()
        t_start = time.perf_counter()
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            body = None
        if (not isinstance(body, dict) or not isinstance(body.get("messages"), list)
                or not all(isinstance(m, dict) and isinstance(m.get("content"), (str, list))
                           for m in body["messages"])):
            up = await self.client.post("/v1/messages", params=params, content=raw, headers=_fwd_headers(request))
            return Response(up.content, status_code=up.status_code, headers=_resp_headers(up))

        session_id = _session_id(request, body)
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", session_id):
            session_id = "sid-" + hashlib.sha256(session_id.encode("utf-8", "surrogatepass")).hexdigest()[:24]
        project, title = labels(session_id, body)
        if self.settings.record_dir:
            with tempfile.NamedTemporaryFile(dir=self.settings.record_dir, prefix=session_id[:8] + "-",
                                             suffix=".json", delete=False) as recording:
                recording.write(raw)
        client_name = (request.headers.get("user-agent") or "")[:80]
        model = body.get("model")
        stream = bool(body.get("stream"))

        res = self.engine.compress(session_id, body)
        if res.applied:
            self.ledger.record_elisions(session_id, res.new)
        exact_task = None
        if res.compaction_event and self.settings.exact_counting and res.applied:
            exact_task = asyncio.create_task(self._exact_removed(request, body, res.body))

        out_bytes = json.dumps(res.body).encode("utf-8") if res.applied else raw
        headers = _fwd_headers(request)
        headers["content-length"] = str(len(out_bytes))
        extra = self._savings_headers(session_id, res)

        async def finish(status: int, usage: Usage) -> None:
            exact = None
            if exact_task is not None:
                try:
                    exact = await asyncio.wait_for(exact_task, 8.0)
                except Exception:  # noqa: BLE001 - best effort
                    exact = None
                if exact is not None and res.tokens_removed:
                    self.exact_scale[session_id] = exact / res.tokens_removed
            elif session_id in self.exact_scale:
                exact = int(res.tokens_removed * self.exact_scale[session_id])
            if usage.prompt_tokens and status == 200:
                ratio = self.estimator.calibrate(model, res.chars_after, usage.prompt_tokens)
                self.ledger.save_calibration(model, ratio)
            rec = RequestRecord(
                session_id=session_id, model=model, stream=stream, status=status,
                latency_ms=(time.perf_counter() - t_start) * 1000, compress_ms=res.elapsed_ms,
                est_before=res.est_before, est_after=res.est_after, tokens_removed=res.tokens_removed,
                chars_removed=res.chars_removed, usage=usage, compaction=res.compaction_event,
                prefix_stable=res.prefix_stable, client_prefix_stable=res.client_prefix_stable,
                elisions_active=len(res.applied), elisions_new=len(res.new), restores=len(res.restored), exact_removed=exact,
                client=client_name, policy=self.engine.policy.name, project=project, title=title,
            )
            m = self.ledger.record(rec)
            log.info(
                "%s %s removed=%d (%.0f%%) prompt=%d cache_hit=%.0f%% net_saved=$%.4f%s",
                session_id[:8], model, rec.tokens_removed,
                100 * rec.tokens_removed / max(1, rec.tokens_removed + usage.prompt_tokens),
                usage.prompt_tokens, 100 * usage.cache_hit_ratio, m["net_saved"],
                " COMPACTION" if res.compaction_event else "",
            )

        if not stream:
            up = await self.client.post("/v1/messages", params=params, content=out_bytes, headers=headers)
            usage = Usage()
            try:
                usage = Usage.from_api(up.json().get("usage"))
            except Exception:  # noqa: BLE001
                pass
            await finish(up.status_code, usage)
            return Response(up.content, status_code=up.status_code, headers={**_resp_headers(up), **extra})

        # Streaming: open upstream inside the generator so the connection lives
        # exactly as long as the client is reading. Bytes pass through untouched;
        # we only *observe* SSE events to pick up usage.
        req = self.client.build_request("POST", "/v1/messages", params=params, content=out_bytes, headers=headers)
        up = await self.client.send(req, stream=True)
        if up.status_code != 200:
            content = await up.aread()
            await up.aclose()
            await finish(up.status_code, Usage())
            return Response(content, status_code=up.status_code, headers={**_resp_headers(up), **extra})

        async def gen() -> AsyncIterator[bytes]:
            usage = Usage()
            buf = b""
            try:
                async for chunk in up.aiter_bytes():
                    yield chunk
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        _observe_sse_line(line, usage)
            finally:
                await up.aclose()
                await finish(up.status_code, usage)

        return StreamingResponse(gen(), status_code=200, headers={**_resp_headers(up), **extra}, media_type="text/event-stream")

    # ------------------------------------------------------------------ helpers
    def _savings_headers(self, session_id: str, res: CompressionResult) -> dict[str, str]:
        h = {
            "x-ctxproxy-session": session_id,
            "x-ctxproxy-tokens-removed": str(res.tokens_removed),
            "x-ctxproxy-elisions": str(len(res.applied)),
            "x-ctxproxy-compaction": "1" if res.compaction_event else "0",
            "x-ctxproxy-restored": ",".join(e.ref for e in res.restored),
        }
        s = self.ledger.session_summary(session_id)
        if s:
            h["x-ctxproxy-session-tokens-removed"] = str(int(s["tokens_removed"]))
            h["x-ctxproxy-session-net-saved-usd"] = f"{s['net_saved']:.4f}"
        return h

    async def _exact_removed(self, request: Request, original: dict[str, Any], compressed: dict[str, Any]) -> int | None:
        """Anchor the estimate: count_tokens(original) - count_tokens(compressed).

        Free on the Anthropic API, runs concurrently with the real request, and
        only at compaction events (the elision set is frozen in between, so the
        ratio it yields stays valid until the next event).
        """
        headers = {k: v for k, v in _fwd_headers(request).items() if k in _AUTH_HEADERS or k == "content-type"}
        headers["content-type"] = "application/json"
        keys = ("model", "system", "messages", "tools", "tool_choice", "thinking")

        async def count(b: dict[str, Any]) -> int:
            payload = {k: b[k] for k in keys if k in b}
            r = await self.client.post("/v1/messages/count_tokens", json=payload, params=request.query_params.multi_items(), headers=headers, timeout=20.0)
            r.raise_for_status()
            return int(r.json()["input_tokens"])

        try:
            a, b = await asyncio.gather(count(original), count(compressed))
            return max(0, a - b)
        except Exception as exc:  # noqa: BLE001
            log.debug("count_tokens unavailable: %s", exc)
            return None


def _observe_sse_line(line: bytes, usage: Usage) -> None:
    if not line.startswith(b"data:"):
        return
    try:
        ev = json.loads(line[5:].strip())
    except Exception:  # noqa: BLE001
        return
    if not isinstance(ev, dict):
        return
    t = ev.get("type")
    if t == "message_start":
        usage.merge(Usage.from_api((ev.get("message") or {}).get("usage")))
    elif t == "message_delta":
        usage.merge(Usage.from_api(ev.get("usage")))


def _fwd_headers(request: Request) -> dict[str, str]:
    headers = {k: v for k, v in request.headers.items() if k.lower() not in _HOP_HEADERS | {"x-ctxproxy-session"}}
    headers["accept-encoding"] = "identity"
    return headers


def _resp_headers(up: httpx.Response) -> dict[str, str]:
    drop = {"content-length", "transfer-encoding", "content-encoding", "connection", "date", "server"}
    return {k: v for k, v in up.headers.items() if k.lower() not in drop}


def _session_id(request: Request, body: dict[str, Any]) -> str:
    """Session attribution, most explicit source first.

    Claude Code sends the session uuid as the `x-claude-code-session-id` header
    and again as JSON inside `metadata.user_id` ({"session_id": ...}); older
    builds used a `..._session_<uuid>` string. Anything else falls back to a
    hash of system prompt + first user message so one conversation still
    groups together.
    """
    for h in ("x-ctxproxy-session", "x-claude-code-session-id"):
        v = request.headers.get(h)
        if v:
            return v
    metadata = body.get("metadata")
    uid = metadata.get("user_id") if isinstance(metadata, dict) else ""
    if not isinstance(uid, str):
        uid = ""
    if uid.startswith("{"):
        try:
            sid = json.loads(uid).get("session_id")
            if sid:
                return str(sid)
        except ValueError:
            pass
    m = _SESSION_RE.search(uid)
    if m:
        return m.group(1)
    first_user = next((text_of(m.get("content")) for m in body.get("messages", []) if m.get("role") == "user"), "")
    seed = text_of(body.get("system"))[:4000] + "\n" + first_user[:2000]
    return "anon-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]


def create_app(settings: Settings | None = None) -> Starlette:
    return ProxyApp(settings).app
