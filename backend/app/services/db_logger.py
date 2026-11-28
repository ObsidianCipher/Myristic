"""Non-blocking event subscriber with a single SQLite writer thread."""
from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path

from app.db.sqlite import Database, SQLiteViolationRepository

log = logging.getLogger("db_logger")


class DbLogger:
    def __init__(self, bus, database: Database, repository: SQLiteViolationRepository,
                 evidence_store, clock, batch_ms: int = 200, retention_days: int = 30,
                 evidence_max_mb: float = 512, queue_size: int = 5000):
        self.bus = bus
        self.database = database
        self.repository = repository
        self.evidence_store = evidence_store
        self.clock = clock
        self.batch_s = max(0.01, float(batch_ms) / 1000)
        self.retention_days = max(0, int(retention_days))
        self.evidence_max_bytes = max(0, int(evidence_max_mb * 1024 * 1024))
        self._queue: queue.Queue = queue.Queue(maxsize=max(1, int(queue_size)))
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._dropped = 0
        self._rows_written = 0
        self._errors = 0
        self._last_error = None
        self._last_prune = 0.0
        self._callback = self._on_event
        self._lock = threading.Lock()

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self.database.migrate()
        self._stopping.clear()
        self.bus.subscribe("*", self._callback, name="sqlite-writer")
        self._thread = threading.Thread(target=self._run, name="sqlite-writer", daemon=True)
        self._thread.start()

    def stop(self):
        self.bus.unsubscribe(self._callback)
        self._queue.join()
        self._stopping.set()
        if self._thread:
            self._thread.join(timeout=10)
            if self._thread.is_alive():
                log.error("SQLite writer did not stop before timeout")

    def _on_event(self, event):
        if event.topic not in {
            "violation.detected", "violation.enriched",
            "announce.queued", "announce.played", "announce.dropped",
        }:
            return
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except queue.Empty:
                pass
            with self._lock:
                self._dropped += 1
            try:
                self._queue.put_nowait(event)
            except queue.Full:
                with self._lock:
                    self._dropped += 1
                log.error("SQLite event queue full; event dropped: %s", event.topic)

    def _run(self):
        conn = self.database.connection()
        batch = []
        try:
            while not self._stopping.is_set() or not self._queue.empty() or batch:
                try:
                    event = self._queue.get(timeout=self.batch_s)
                    batch.append(event)
                    while len(batch) < 100:
                        try:
                            batch.append(self._queue.get_nowait())
                        except queue.Empty:
                            break
                except queue.Empty:
                    pass
                if batch:
                    self._write_batch(conn, batch)
                    for _ in batch:
                        self._queue.task_done()
                    batch.clear()
                if time.monotonic() - self._last_prune >= 60:
                    self._prune(conn)
        finally:
            conn.close()

    def _write_batch(self, conn, batch):
        written = 0
        try:
            for event in batch:
                payload = event.payload
                if event.topic == "violation.detected":
                    self.repository.upsert(conn, payload, self.clock.now())
                    self._persist_complete_evidence(conn, str(payload.get("id", "")))
                    written += 1
                elif event.topic == "violation.enriched":
                    self.repository.enrich(conn, payload)
                    written += 1
                else:
                    self.repository.add_announcement(conn, event.to_dict(), self.clock.now())
                    written += 1
            conn.commit()
            with self._lock:
                self._rows_written += written
        except Exception as exc:
            conn.rollback()
            with self._lock:
                self._errors += 1
                self._last_error = str(exc)
            log.exception("SQLite event batch failed")

    def _persist_complete_evidence(self, conn, violation_id: str):
        if not violation_id or self.evidence_store is None:
            return
        deadline = time.monotonic() + 0.5
        evidence = None
        while time.monotonic() < deadline:
            evidence = self.evidence_store.get(violation_id)
            if evidence is not None:
                break
            time.sleep(0.01)
        if evidence is None:
            return
        deadline = time.monotonic() + 5.0
        while not evidence.complete and time.monotonic() < deadline:
            time.sleep(0.02)
        if evidence.complete:
            self.repository.write_evidence(conn, violation_id, evidence.snapshot_jpeg or b"",
                                           list(evidence.clip_frames))

    def _prune(self, conn):
        try:
            self.repository.prune(conn, self.clock.now(), self.retention_days,
                                  self.evidence_max_bytes)
            conn.commit()
        except Exception as exc:
            conn.rollback()
            with self._lock:
                self._errors += 1
                self._last_error = str(exc)
            log.exception("SQLite retention pruning failed")
        self._last_prune = time.monotonic()

    def status(self):
        try:
            size = 0 if self.database.path == ":memory:" else Path(self.database.path).stat().st_size
        except FileNotFoundError:
            size = 0
        with self._lock:
            return {
                "queue_depth": self._queue.qsize(),
                "queue_dropped": self._dropped,
                "rows_written": self._rows_written,
                "errors": self._errors,
                "last_error": self._last_error,
                "db_size_bytes": size,
                "running": bool(self._thread and self._thread.is_alive()),
            }
