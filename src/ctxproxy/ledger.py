"""SQLite ledger: the source of truth for "did we actually save anything?".

One row per proxied request with the provider's *billed* usage, our removed
estimate, the cache state, and the money. Session-level rollups are computed
from rows, never cached, so the report cannot drift from the data.

Savings model (documented so it can be argued with):
  tokens_removed      = estimated tokens of the elided content (calibrated)
  prompt_tokens       = input + cache_creation + cache_read (billed)
  baseline_prompt     = prompt_tokens + tokens_removed
  gross_saved_usd     = tokens_removed * blended_input_rate(this request)
  compaction_penalty  = extra cache-write cost on requests where *our* rewrite
                        broke the prefix (prefix_stable == 0 and the client's
                        own history was stable): cache_creation * (write - read)
  net_saved_usd       = gross_saved_usd - compaction_penalty
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .pricing import Usage, blended_input_rate, input_cost_usd, output_cost_usd, price_for

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, client TEXT, model TEXT, policy TEXT,
  started_at REAL, last_seen REAL, project TEXT, title TEXT
);
CREATE TABLE IF NOT EXISTS requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL, ts REAL NOT NULL, model TEXT, stream INTEGER,
  status INTEGER, latency_ms REAL, compress_ms REAL,
  est_before INTEGER, est_after INTEGER, tokens_removed INTEGER, chars_removed INTEGER,
  exact_removed INTEGER,
  input_tokens INTEGER, cache_read INTEGER, cache_write INTEGER, output_tokens INTEGER,
  compaction INTEGER, prefix_stable INTEGER, client_prefix_stable INTEGER,
  input_cost REAL, output_cost REAL, gross_saved REAL, penalty REAL, net_saved REAL,
  elisions_active INTEGER, elisions_new INTEGER, restores INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS requests_session ON requests(session_id, ts);
CREATE TABLE IF NOT EXISTS elisions (
  ref TEXT NOT NULL, session_id TEXT NOT NULL, fp TEXT, kind TEXT, tool_name TEXT, path TEXT,
  est_tokens INTEGER, chars INTEGER, score REAL, reasons TEXT, stub TEXT, original TEXT,
  created_at REAL, PRIMARY KEY (session_id, ref)
);
CREATE INDEX IF NOT EXISTS elisions_ref ON elisions(ref);
CREATE TABLE IF NOT EXISTS calibration (model TEXT PRIMARY KEY, chars_per_token REAL, updated_at REAL);
"""


@dataclass
class RequestRecord:
    session_id: str
    model: str | None
    stream: bool
    status: int
    latency_ms: float
    compress_ms: float
    est_before: int
    est_after: int
    tokens_removed: int
    chars_removed: int
    usage: Usage
    compaction: bool
    prefix_stable: bool | None
    client_prefix_stable: bool | None
    elisions_active: int
    elisions_new: int
    restores: int = 0
    exact_removed: int | None = None
    client: str | None = None
    policy: str | None = None
    project: str | None = None
    title: str | None = None

    def money(self) -> dict[str, float]:
        removed = self.exact_removed if self.exact_removed is not None else self.tokens_removed
        # No billed prompt tokens (non-200, aborted stream, usage missing) => we
        # cannot claim we saved anything on this request.
        rate = blended_input_rate(self.model, self.usage) if self.usage.prompt_tokens else 0.0
        gross = removed * rate
        penalty = 0.0
        # Only charge ourselves for busts we caused: our prefix moved while the
        # client's own history was still a clean append.
        if self.prefix_stable is False and self.client_prefix_stable is not False:
            p = price_for(self.model)
            penalty = self.usage.cache_creation_input_tokens * (p.cache_write - p.cache_read) / 1_000_000
        return {
            "input_cost": input_cost_usd(self.model, self.usage),
            "output_cost": output_cost_usd(self.model, self.usage),
            "gross_saved": gross,
            "penalty": penalty,
            "net_saved": gross - penalty,
        }


class Ledger:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._conn:
            self._conn.executescript(_SCHEMA)
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(sessions)")}
            for col in ("project", "title"):
                if col not in cols:
                    self._conn.execute(f"ALTER TABLE sessions ADD COLUMN {col} TEXT")

    # ---------------------------------------------------------------- writes
    def record(self, r: RequestRecord) -> dict[str, float]:
        m = r.money()
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO sessions(id, client, model, policy, started_at, last_seen, project, title) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen, model=excluded.model, "
                "client=COALESCE(excluded.client, sessions.client), project=COALESCE(sessions.project, excluded.project), "
                "title=COALESCE(sessions.title, excluded.title)",
                (r.session_id, r.client, r.model, r.policy, now, now, r.project, r.title),
            )
            self._conn.execute(
                "INSERT INTO requests(session_id, ts, model, stream, status, latency_ms, compress_ms, est_before, est_after, "
                "tokens_removed, chars_removed, exact_removed, input_tokens, cache_read, cache_write, output_tokens, compaction, "
                "prefix_stable, client_prefix_stable, input_cost, output_cost, gross_saved, penalty, net_saved, "
                "elisions_active, elisions_new, restores) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    r.session_id, now, r.model, int(r.stream), r.status, r.latency_ms, r.compress_ms, r.est_before,
                    r.est_after, r.tokens_removed, r.chars_removed, r.exact_removed, r.usage.input_tokens,
                    r.usage.cache_read_input_tokens, r.usage.cache_creation_input_tokens, r.usage.output_tokens,
                    int(r.compaction), _tri(r.prefix_stable), _tri(r.client_prefix_stable), m["input_cost"],
                    m["output_cost"], m["gross_saved"], m["penalty"], m["net_saved"], r.elisions_active, r.elisions_new,
                    r.restores,
                ),
            )
        return m

    def record_elisions(self, session_id: str, elisions: Iterable[Any]) -> None:
        rows = [
            (
                e.ref, session_id, e.fp, e.kind, e.tool_name, e.path, e.est_tokens, e.chars, e.score,
                json.dumps(e.reasons), e.stub, json.dumps(e.original, default=str), e.created_at,
            )
            for e in elisions
        ]
        if not rows:
            return
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT OR IGNORE INTO elisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", rows
            )

    def save_calibration(self, model: str | None, ratio: float) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO calibration VALUES(?,?,?) ON CONFLICT(model) DO UPDATE SET "
                "chars_per_token=excluded.chars_per_token, updated_at=excluded.updated_at",
                (model or "", ratio, time.time()),
            )

    def load_calibration(self) -> dict[str, float]:
        return {r["model"]: r["chars_per_token"] for r in self._conn.execute("SELECT * FROM calibration")}

    def forget(self, prefix: str) -> int:
        """Delete every session whose id starts with `prefix`. Returns sessions removed."""
        if not prefix:
            raise ValueError("session prefix cannot be empty")
        with self._lock, self._conn:
            ids = [r[0] for r in self._conn.execute(
                "SELECT id FROM sessions WHERE instr(id, ?1)=1 "
                "UNION SELECT session_id FROM requests WHERE instr(session_id, ?1)=1 "
                "UNION SELECT session_id FROM elisions WHERE instr(session_id, ?1)=1", (prefix,)
            )]
            for sid in ids:
                self._conn.execute("DELETE FROM requests WHERE session_id=?", (sid,))
                self._conn.execute("DELETE FROM elisions WHERE session_id=?", (sid,))
                self._conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
        return len(set(ids))

    def label(self, session_id: str, project: str | None = None, title: str | None = None) -> None:
        with self._lock, self._conn:
            self._conn.execute("INSERT OR IGNORE INTO sessions(id, started_at, last_seen) VALUES(?, ?, ?)",
                               (session_id, time.time(), time.time()))
            if project is not None:
                self._conn.execute("UPDATE sessions SET project=? WHERE id=?", (project, session_id))
            if title is not None:
                self._conn.execute("UPDATE sessions SET title=? WHERE id=?", (title, session_id))

    def merge(self, src_prefix: str, dst: str) -> int:
        """Re-attribute sessions matching `src_prefix` to session `dst`."""
        if not src_prefix or not dst:
            raise ValueError("source prefix and destination cannot be empty")
        with self._lock, self._conn:
            ids = [r[0] for r in self._conn.execute(
                "SELECT DISTINCT session_id FROM requests WHERE instr(session_id, ?)=1 AND session_id != ?",
                (src_prefix, dst))]
            if not ids:
                return 0
            self._conn.execute("INSERT OR IGNORE INTO sessions(id) VALUES(?)", (dst,))
            for sid in ids:
                self._conn.execute("UPDATE requests SET session_id=? WHERE session_id=?", (dst, sid))
                # Legacy numeric refs can overlap. Roll back instead of losing originals.
                self._conn.execute("UPDATE elisions SET session_id=? WHERE session_id=?", (dst, sid))
                self._conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
            self._conn.execute(
                "UPDATE sessions SET started_at=(SELECT MIN(ts) FROM requests WHERE session_id=?1), "
                "last_seen=(SELECT MAX(ts) FROM requests WHERE session_id=?1) WHERE id=?1", (dst,))
        return len(ids)

    # ----------------------------------------------------------------- reads
    def recall(self, ref: str, session_id: str | None = None) -> dict[str, Any] | None:
        if session_id:
            row = self._conn.execute("SELECT * FROM elisions WHERE ref=? AND session_id=?",
                                     (ref, session_id)).fetchone()
        else:
            rows = self._conn.execute("SELECT * FROM elisions WHERE ref=? LIMIT 2", (ref,)).fetchall()
            row = rows[0] if len(rows) == 1 else None
        if not row:
            return None
        d = dict(row)
        d["original"] = json.loads(d["original"])
        d["reasons"] = json.loads(d["reasons"])
        return d

    def elisions(self, session_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT ref, kind, tool_name, path, est_tokens, chars, score, reasons, created_at FROM elisions "
            "WHERE session_id=? ORDER BY created_at", (session_id,)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["reasons"] = json.loads(d["reasons"])
            out.append(d)
        return out

    def session_summary(self, session_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(_SUMMARY_SQL + " WHERE r.session_id=? GROUP BY r.session_id", (session_id,)).fetchone()
        return _finish(dict(row)) if row and row["requests"] else None

    def sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            _SUMMARY_SQL + " GROUP BY r.session_id ORDER BY MAX(r.ts) DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_finish(dict(r)) for r in rows]

    def latest_session_id(self) -> str | None:
        row = self._conn.execute("SELECT id FROM sessions ORDER BY last_seen DESC LIMIT 1").fetchone()
        return row["id"] if row else None

    def totals(self) -> dict[str, Any]:
        row = self._conn.execute(_SUMMARY_SQL.replace("r.session_id AS session_id,", "'ALL' AS session_id,")).fetchone()
        return _finish(dict(row)) if row and row["requests"] else _finish({"session_id": "ALL", "requests": 0})

    def timeline(self, session_id: str | None = None, limit: int = 3000) -> list[dict[str, Any]]:
        """Per-request rows, oldest first, shaped for charts."""
        q = ("SELECT session_id, ts, model, input_tokens, cache_read, cache_write, output_tokens, tokens_removed, "
             "exact_removed, compaction, restores, prefix_stable, client_prefix_stable, gross_saved, penalty, net_saved, "
             "input_cost, output_cost, compress_ms, elisions_active FROM requests")
        args: tuple = ()
        if session_id:
            q += " WHERE session_id=?"
            args = (session_id,)
        q += " ORDER BY ts DESC LIMIT ?"
        rows = [dict(r) for r in self._conn.execute(q, args + (limit,)).fetchall()]
        rows.reverse()
        out = []
        for r in rows:
            billed = r["input_tokens"] + r["cache_read"] + r["cache_write"]
            removed = r["exact_removed"] if r["exact_removed"] is not None else r["tokens_removed"]
            out.append({**r, "billed": billed, "removed": removed, "baseline": billed + removed,
                        "cache_hit": (r["cache_read"] / billed) if billed else 0.0})
        return out

    def requests(self, session_id: str, limit: int = 200) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM requests WHERE session_id=? ORDER BY ts DESC LIMIT ?", (session_id, limit)
        ).fetchall()
        return [dict(r) for r in rows]


_SUMMARY_SQL = """
SELECT r.session_id AS session_id,
       MAX(s.client) AS client, MAX(r.model) AS model, MAX(s.policy) AS policy, MAX(s.project) AS project, MAX(s.title) AS title,
       COUNT(*) AS requests, MIN(r.ts) AS started_at, MAX(r.ts) AS last_seen,
       SUM(r.input_tokens + r.cache_read + r.cache_write) AS prompt_tokens,
       SUM(r.cache_read) AS cache_read, SUM(r.cache_write) AS cache_write,
       SUM(r.output_tokens) AS output_tokens,
       SUM(COALESCE(r.exact_removed, r.tokens_removed)) AS tokens_removed,
       SUM(r.compaction) AS compactions, SUM(r.restores) AS restores,
       SUM(CASE WHEN r.prefix_stable=0 AND COALESCE(r.client_prefix_stable,1)=1 THEN 1 ELSE 0 END) AS busts_ours,
       SUM(CASE WHEN r.client_prefix_stable=0 THEN 1 ELSE 0 END) AS busts_client,
       SUM(r.input_cost) AS input_cost, SUM(r.output_cost) AS output_cost,
       SUM(r.gross_saved) AS gross_saved, SUM(r.penalty) AS penalty, SUM(r.net_saved) AS net_saved,
       AVG(r.compress_ms) AS avg_compress_ms, MAX(r.elisions_active) AS elisions_active
FROM requests r LEFT JOIN sessions s ON s.id = r.session_id
"""


def _finish(d: dict[str, Any]) -> dict[str, Any]:
    for k, v in list(d.items()):
        if v is None and k not in ("client", "model", "policy", "project", "title"):
            d[k] = 0
    prompt = d.get("prompt_tokens", 0) or 0
    removed = d.get("tokens_removed", 0) or 0
    baseline = prompt + removed
    d["baseline_prompt_tokens"] = baseline
    d["savings_pct"] = (100.0 * removed / baseline) if baseline else 0.0
    d["cache_hit_ratio"] = (d.get("cache_read", 0) / prompt) if prompt else 0.0
    d["cost_total"] = (d.get("input_cost", 0) or 0) + (d.get("output_cost", 0) or 0)
    return d


def _tri(v: bool | None) -> int | None:
    return None if v is None else int(v)
