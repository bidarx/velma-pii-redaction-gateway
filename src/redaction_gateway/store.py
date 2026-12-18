"""SQLite audit log. Holds timings, tag counts and failures. Never text, never audio."""

from __future__ import annotations

import json
import sqlite3
import threading
import time

_SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id TEXT PRIMARY KEY,
    started_at REAL NOT NULL,
    ended_at REAL,
    status TEXT NOT NULL,
    reason TEXT,
    duration_ms INTEGER,
    utterances INTEGER NOT NULL DEFAULT 0,
    redactions INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id TEXT NOT NULL,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_call ON events (call_id);
"""


def _percentile(values: list[int], pct: float) -> int:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(pct / 100 * (len(ordered) - 1))))
    return ordered[index]


class Store:
    def __init__(self, path: str):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            if path != ":memory:":
                # WAL with synchronous=NORMAL: a commit no longer waits for an fsync. Events are
                # written from the event loop, so this keeps a busy gateway from stalling on disk.
                # A crash can lose the last few events, never corrupt the log.
                self._db.execute("PRAGMA journal_mode=WAL")
                self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.executescript(_SCHEMA)

    def start_call(self, call_id: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO calls (id, started_at, status) VALUES (?, ?, 'running')", (call_id, time.time())
            )
            self._db.commit()

    def add_event(self, call_id: str, kind: str, detail: dict) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO events (call_id, ts, kind, detail) VALUES (?, ?, ?, ?)",
                (call_id, time.time(), kind, json.dumps(detail, sort_keys=True)),
            )
            if kind == "utterance":
                self._db.execute(
                    "UPDATE calls SET utterances = utterances + 1, redactions = redactions + ? WHERE id = ?",
                    (sum(detail.get("tags", {}).values()), call_id),
                )
            self._db.commit()

    def end_call(self, call_id: str, status: str, reason: str | None, duration_ms: int | None) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE calls SET ended_at = ?, status = ?, reason = ?, duration_ms = ? WHERE id = ?",
                (time.time(), status, reason, duration_ms, call_id),
            )
            self._db.commit()

    def calls(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM calls ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def call(self, call_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
            if row is None:
                return None
            events = self._db.execute(
                "SELECT ts, kind, detail FROM events WHERE call_id = ? ORDER BY id", (call_id,)
            ).fetchall()
        return {**dict(row), "events": [{"ts": e["ts"], "kind": e["kind"], **json.loads(e["detail"])} for e in events]}

    def lag_stats(self) -> dict:
        """Delay between the end of an utterance's speech and its redacted output leaving the gateway."""
        with self._lock:
            rows = self._db.execute("SELECT detail FROM events WHERE kind = 'utterance'").fetchall()
        lags = [d["lag_ms"] for d in (json.loads(r["detail"]) for r in rows) if d.get("lag_ms") is not None]
        if not lags:
            return {"utterances": 0}
        return {
            "utterances": len(lags),
            "p50_ms": _percentile(lags, 50),
            "p95_ms": _percentile(lags, 95),
            "max_ms": max(lags),
        }

    def dump(self) -> str:
        """Everything in the database as SQL text, WAL included. For leak scans and tests."""
        with self._lock:
            return "\n".join(self._db.iterdump())

    def close(self) -> None:
        with self._lock:
            self._db.close()
