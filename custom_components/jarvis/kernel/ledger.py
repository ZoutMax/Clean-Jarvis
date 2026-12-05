"""Event ledger (kernel Phase 1, docs/KERNEL_PLAN.md).

The durable sink behind the event bus: every published :class:`JarvisEvent` is
recorded here, giving the queryable, correlated trail that is Phase 1's whole
point. Records are buffered in memory (cheap, safe to call from an event-loop
callback) and written to SQLite in batches by :meth:`flush`, which does the
blocking I/O and is meant to run off the loop (an executor job on a scheduler
tick, and once more on unload). This keeps a high-frequency source like
``state_changed`` from ever blocking the loop on a per-event write.

Storage goes through ``kernel.persistence`` so the ledger opens connections and
sequences its schema the one canonical way. It is its own database file; no
existing store is touched.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from typing import List

from . import persistence
from .event import JarvisEvent

_LOGGER = logging.getLogger(__name__)

# Schema migrations, applied in order exactly once (see persistence.run_migrations).
_MIGRATIONS = [
    lambda conn: conn.execute(
        "CREATE TABLE IF NOT EXISTS events ("
        " id TEXT PRIMARY KEY,"
        " ts REAL NOT NULL,"
        " type TEXT NOT NULL,"
        " source TEXT NOT NULL,"
        " subject TEXT,"
        " location TEXT,"
        " data TEXT NOT NULL DEFAULT '{}',"
        " confidence REAL,"
        " importance REAL,"
        " causality TEXT NOT NULL DEFAULT '[]',"
        " correlation_id TEXT)"
    ),
    lambda conn: conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events (ts)"),
    lambda conn: conn.execute("CREATE INDEX IF NOT EXISTS idx_events_type ON events (type)"),
    lambda conn: conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_events_corr ON events (correlation_id)"),
]


class EventLedger:
    """Buffers JarvisEvents and flushes them to SQLite in batches.

    ``record`` is cheap and loop-safe; ``flush`` does the blocking write and
    should be called off the event loop. If the buffer exceeds ``max_buffer``
    (a storm with no flush), the oldest entries are dropped and counted rather
    than growing without bound — the ledger is a shadow trail, never a liability.
    """

    def __init__(self, db_path: str, *, max_buffer: int = 5000) -> None:
        self._db_path = db_path
        self._max_buffer = max_buffer
        self._buffer: List[JarvisEvent] = []
        self._lock = threading.Lock()
        self._dropped = 0
        self._schema_ready = False

    # ── write path ───────────────────────────────────────────────────────────
    def record(self, event: JarvisEvent) -> None:
        """Buffer one event. Cheap and non-blocking; safe on the event loop."""
        with self._lock:
            self._buffer.append(event)
            overflow = len(self._buffer) - self._max_buffer
            if overflow > 0:
                del self._buffer[:overflow]
                self._dropped += overflow

    def flush(self) -> int:
        """Write buffered events to SQLite in one transaction. Returns the count.

        Blocking I/O — call off the event loop. On a write error the drained
        events are restored to the front of the buffer so nothing is silently lost.
        """
        with self._lock:
            if not self._buffer:
                return 0
            batch = self._buffer
            self._buffer = []
        try:
            self._ensure_schema()
            with persistence.transaction(self._db_path) as conn:
                conn.executemany(
                    "INSERT OR IGNORE INTO events "
                    "(id, ts, type, source, subject, location, data, confidence, "
                    " importance, causality, correlation_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [self._row(e) for e in batch],
                )
            return len(batch)
        except Exception as exc:
            with self._lock:  # put the batch back; try again on the next flush
                self._buffer[:0] = batch
                overflow = len(self._buffer) - self._max_buffer
                if overflow > 0:
                    del self._buffer[:overflow]
                    self._dropped += overflow
            _LOGGER.debug("event ledger: flush failed, %d event(s) requeued: %s",
                          len(batch), exc)
            return 0

    def _ensure_schema(self) -> None:
        if not self._schema_ready:
            persistence.run_migrations(self._db_path, _MIGRATIONS)
            self._schema_ready = True

    @staticmethod
    def _row(e: JarvisEvent) -> tuple:
        return (
            e.id, e.ts, e.type, e.source, e.subject, e.location,
            json.dumps(e.data, default=str, sort_keys=True),
            e.confidence, e.importance,
            json.dumps(list(e.causality)),
            e.correlation_id,
        )

    # ── read path (the queryable trail) ────────────────────────────────────────
    def query_recent(self, limit: int = 50) -> List[dict]:
        """Most recent events, newest first. Flushes pending writes first."""
        self.flush()
        return self._query(
            "SELECT * FROM events ORDER BY ts DESC LIMIT ?", (int(limit),))

    def query_by_correlation(self, correlation_id: str, limit: int = 200) -> List[dict]:
        """All events in one correlation chain, oldest first."""
        self.flush()
        return self._query(
            "SELECT * FROM events WHERE correlation_id = ? ORDER BY ts ASC LIMIT ?",
            (str(correlation_id), int(limit)))

    def _query(self, sql: str, params: tuple) -> List[dict]:
        try:
            self._ensure_schema()
            conn = persistence.connect(self._db_path)
            try:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(sql, params).fetchall()
            finally:
                conn.close()
        except Exception as exc:
            _LOGGER.debug("event ledger: query failed: %s", exc)
            return []
        return [self._row_to_dict(r) for r in rows]

    @staticmethod
    def _row_to_dict(row) -> dict:
        d = dict(row)
        for k, default in (("data", {}), ("causality", [])):
            try:
                d[k] = json.loads(d[k]) if d.get(k) else default
            except Exception:
                d[k] = default
        return d

    # ── retention (jh-events-retention-256, Clean Jarvis stage 2) ─────────────────────────────────────────────────────────────
    def purge(self, keep_days, *, batch: int = 5000, pause: float = 0.05, max_seconds: float = 900.0, now=None,
              vacuum: bool = True, vacuum_min_bytes: int = 64 * 1024 * 1024, vacuum_min_share: float = 0.2) -> dict:
        """Remove events older than keep_days (0 or less: nothing), counting them per day, type and source in events_daily first.
        Blocking I/O: call off the event loop. Batches of `batch` rows with a short pause between, so other writers get in; stops
        after max_seconds ("more": True then). Returns what was done. Never raises."""
        import time as _t
        out = {"deleted": 0, "more": False, "vacuumed": False, "incremental": False, "bytes_before": 0, "bytes_after": 0}
        try:
            days = float(keep_days or 0)
        except (TypeError, ValueError):
            return out
        if days <= 0:
            return out
        try:
            import os as _os
            out["bytes_before"] = _os.path.getsize(self._db_path) if _os.path.exists(self._db_path) else 0
            if not out["bytes_before"]:
                return out
            self._ensure_schema()
            cutoff = (now if now is not None else _t.time()) - days * 86400.0
            started = _t.monotonic()
            with persistence.transaction(self._db_path) as conn:
                conn.execute("CREATE TABLE IF NOT EXISTS events_daily (day TEXT NOT NULL, type TEXT NOT NULL, source TEXT NOT NULL,"
                             " n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, type, source))")
            busy = 0
            while True:
                try:
                    n_rows = self._jh_purge_batch(cutoff, int(batch))
                except sqlite3.OperationalError:   # the ledger's own write holds the file: wait a little, then go on
                    busy += 1
                    if busy > 50:
                        raise
                    _t.sleep(0.2)
                    continue
                if not n_rows:
                    break
                out["deleted"] += n_rows
                rows = range(n_rows)
                if len(rows) < batch:
                    break
                if _t.monotonic() - started >= max_seconds:   # >= : a 0 limit stops after one batch (Windows clock steps of ~16 ms made > flaky)
                    out["more"] = True
                    break
                if pause:
                    _t.sleep(pause)
            if vacuum and not out["more"]:
                self._jh_compact(out, vacuum_min_bytes, vacuum_min_share)
            out["bytes_after"] = _os.path.getsize(self._db_path) if _os.path.exists(self._db_path) else 0
        except Exception as exc:  # noqa: BLE001 - a shadow trail never breaks anything
            _LOGGER.debug("event ledger: purge failed: %s", exc)
            out["error"] = type(exc).__name__
        return out

    def _jh_purge_batch(self, cutoff, batch) -> int:
        """One batch in one IMMEDIATE transaction (it takes the write lock first, so it never deadlocks with a flush)."""
        import time as _t
        conn = persistence.connect(self._db_path)
        try:
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute("SELECT rowid, ts, type, source FROM events WHERE ts < ? ORDER BY ts LIMIT ?",
                                    (cutoff, batch)).fetchall()
                counts = {}
                for _rid, ts, typ, src in rows:
                    key = (_t.strftime("%Y-%m-%d", _t.gmtime(ts)), str(typ), str(src))
                    counts[key] = counts.get(key, 0) + 1
                if rows:
                    conn.executemany("INSERT INTO events_daily (day, type, source, n) VALUES (?, ?, ?, ?) "
                                     "ON CONFLICT(day, type, source) DO UPDATE SET n = n + excluded.n",
                                     [(d, ty, s, n) for (d, ty, s), n in counts.items()])
                    conn.executemany("DELETE FROM events WHERE rowid = ?", [(r[0],) for r in rows])
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            return len(rows)
        finally:
            conn.close()

    # jh-ledger-compact-310 (review 1.0.0): never on the loop; incremental in small chunks; the one full VACUUM (the switch to
    # incremental mode) only with free disk >= 2x the file and in the quiet hours; size before/after logged.
    JH_QUIET_HOURS = (0, 6)        # local hours [from, to) in which the one-time full VACUUM may run
    JH_CHUNK_PAGES = 1024          # pages handed back per incremental step
    JH_COMPACT_SECONDS = 120.0     # the most one run spends handing pages back
    JH_BUSY_MS = 2000              # the compaction connection waits at most this long for the file

    @staticmethod
    def _jh_on_loop() -> bool:
        try:
            import asyncio as _aio
            _aio.get_running_loop()
            return True
        except RuntimeError:
            return False

    def _jh_quiet_now(self) -> bool:
        import time as _t
        a, b = self.JH_QUIET_HOURS
        h = _t.localtime().tm_hour
        return a <= h < b if a <= b else (h >= a or h < b)

    def _jh_disk_free(self) -> int:
        import os as _os
        import shutil as _sh
        try:
            return int(_sh.disk_usage(_os.path.dirname(_os.path.abspath(self._db_path)) or ".").free)
        except Exception:  # noqa: BLE001
            return 0

    def _jh_compact(self, out, min_bytes, min_share) -> None:
        import os as _os
        import time as _t
        if self._jh_on_loop():   # never on the event loop (it would hold Home Assistant for the whole rewrite)
            out["compact_skipped"] = "event loop"
            return
        before = _os.path.getsize(self._db_path) if _os.path.exists(self._db_path) else 0
        conn = persistence.connect(self._db_path, timeout=self.JH_BUSY_MS / 1000.0)
        try:
            conn.isolation_level = None
            conn.execute("PRAGMA busy_timeout = %d" % int(self.JH_BUSY_MS))
            page = conn.execute("PRAGMA page_size").fetchone()[0]
            total = conn.execute("PRAGMA page_count").fetchone()[0]
            free = conn.execute("PRAGMA freelist_count").fetchone()[0]
            mode = conn.execute("PRAGMA auto_vacuum").fetchone()[0]
            if mode == 2:   # incremental: hand the free pages back in small chunks, without rewriting the file
                if not free:
                    return
                if self._jh_disk_free() < 2 * self.JH_CHUNK_PAGES * page:   # each step needs about one chunk of journal
                    out["compact_skipped"] = "disk"
                    return
                started = _t.monotonic()
                while free:
                    try:
                        conn.execute("PRAGMA incremental_vacuum(%d)" % int(self.JH_CHUNK_PAGES)).fetchall()
                    except sqlite3.OperationalError:   # busy: the ledger's own write goes first; the next run goes on
                        break
                    out["incremental"] = True
                    left = conn.execute("PRAGMA freelist_count").fetchone()[0]
                    if left >= free or _t.monotonic() - started > self.JH_COMPACT_SECONDS:
                        break
                    free = left
                    _t.sleep(0.05)
            elif free * page >= min_bytes and total and free / total >= min_share:
                need = 2 * before
                if self._jh_disk_free() < need:
                    out["compact_skipped"] = "disk"
                    if not getattr(self, "_jh_disk_warned", False):
                        self._jh_disk_warned = True
                        _LOGGER.warning("JARVIS event trail: %.0f MB could be handed back, but compacting needs %.0f MB free "
                                        "disk (2x the file); skipped. Old events are still removed and the file does not grow.",
                                        free * page / 1e6, need / 1e6)
                    return
                if not self._jh_quiet_now():
                    out["compact_skipped"] = "not quiet hours"
                    return
                conn.execute("PRAGMA auto_vacuum = INCREMENTAL")   # takes effect with this VACUUM; later purges need no rewrite
                conn.execute("VACUUM")
                out["vacuumed"] = True
        except sqlite3.OperationalError as exc:   # busy past the short timeout: try again at the next purge
            out["compact_skipped"] = "busy"
            _LOGGER.debug("JARVIS event trail: compaction put off: %s", exc)
        finally:
            conn.close()
        if out.get("vacuumed") or out.get("incremental"):
            after = _os.path.getsize(self._db_path) if _os.path.exists(self._db_path) else 0
            out["compact_before"], out["compact_after"] = before, after
            _LOGGER.info("JARVIS event trail: file %s: %.0f MB -> %.0f MB", "compacted" if out.get("vacuumed") else
                         "handed free pages back", before / 1e6, after / 1e6)

    def daily_counts(self, days: int = 30) -> List[dict]:
        """The kept aggregates: events per day, type and source (newest days first)."""
        try:
            conn = persistence.connect(self._db_path)
            try:
                conn.row_factory = sqlite3.Row
                return [dict(r) for r in conn.execute(
                    "SELECT day, type, source, n FROM events_daily ORDER BY day DESC, n DESC LIMIT ?", (int(days) * 50,)).fetchall()]
            finally:
                conn.close()
        except Exception:  # noqa: BLE001 - no table yet
            return []

    # ── diagnostics ────────────────────────────────────────────────────────────
    @property
    def dropped(self) -> int:
        return self._dropped

    def pending(self) -> int:
        with self._lock:
            return len(self._buffer)
