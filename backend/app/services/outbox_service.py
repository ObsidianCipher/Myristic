"""Durable edge outbox, cloud clients, and heartbeat publication."""
from __future__ import annotations

import json
import logging
import queue
import random
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Protocol

from app.db.cloud_store import CloudStore
from app.db.sqlite import Database, SQLiteOutboxRepository

log = logging.getLogger("outbox")


@dataclass(frozen=True)
class CloudItemResult:
    id: int
    status_code: int
    error: str | None = None


class CloudClient(Protocol):
    def send(self, batch: list[dict]) -> list[CloudItemResult]: ...


class LoopbackCloudClient:
    def __init__(self, store: CloudStore, clock, batch_cap: int = 100):
        self.store, self.clock = store, clock
        self.batch_cap = max(1, int(batch_cap))
        self.online = True
        self._lock = threading.Lock()

    def set_online(self, online: bool) -> None:
        with self._lock:
            self.online = bool(online)

    def send(self, batch: list[dict]) -> list[CloudItemResult]:
        with self._lock:
            online = self.online
        if not online:
            return [CloudItemResult(item["id"], 503, "loopback cloud is offline")
                    for item in batch]
        if len(batch) > self.batch_cap:
            return [CloudItemResult(item["id"], 413, "batch exceeds cloud cap")
                    for item in batch]
        wire = [{"id": item["id"], "kind": item["kind"], "payload": item["payload"],
                 "idempotency_key": item["idempotency_key"]} for item in batch]
        results = self.store.ingest(wire, self.clock.now())
        by_id = {int(result["id"]): result for result in results if result.get("id") is not None}
        return [CloudItemResult(int(item["id"]),
                                int(by_id.get(int(item["id"]), {}).get("status", 503)),
                                by_id.get(int(item["id"]), {}).get("error"))
                for item in batch]


class HttpCloudClient:
    def __init__(self, base_url: str, api_key: str, timeout_s: float = 5):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_s = float(timeout_s)

    def send(self, batch: list[dict]) -> list[CloudItemResult]:
        body = json.dumps([
            {"id": item["id"], "kind": item["kind"], "payload": item["payload"],
             "idempotency_key": item["idempotency_key"]} for item in batch
        ], ensure_ascii=False, allow_nan=False).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/cloud/ingest", data=body, method="POST",
            headers={"Content-Type": "application/json", "X-Api-Key": self.api_key},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                status_code, data = response.status, response.read()
        except urllib.error.HTTPError as exc:
            status_code, data = exc.code, exc.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return [CloudItemResult(int(item["id"]), 503, str(exc)) for item in batch]
        try:
            results = json.loads(data.decode("utf-8")).get("results", [])
        except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
            return [CloudItemResult(int(item["id"]), status_code,
                                    f"cloud returned invalid response (HTTP {status_code})")
                    for item in batch]
        by_id = {int(result["id"]): result for result in results if result.get("id") is not None}
        return [
            CloudItemResult(
                int(item["id"]),
                int(by_id.get(int(item["id"]), {}).get("status", status_code)),
                by_id.get(int(item["id"]), {}).get("error"),
            )
            for item in batch
        ]


class OutboxWriter:
    """Bus subscriber that quickly transfers events to a disk-writer queue."""

    def __init__(self, bus, database: Database, repository: SQLiteOutboxRepository,
                 clock, gateway_id: str = "gateway0"):
        self.bus, self.database, self.repository, self.clock = bus, database, repository, clock
        self.gateway_id = gateway_id
        self._queue = queue.Queue()
        self._callback = self._on_event
        self._thread = None
        self._stopping = threading.Event()
        self._dropped = 0
        self._lock = threading.Lock()

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self.database.migrate()
        self._stopping.clear()
        self.bus.subscribe("*", self._callback, name="outbox-writer")
        self._thread = threading.Thread(target=self._run, name="outbox-writer", daemon=True)
        self._thread.start()

    def stop(self):
        self.bus.unsubscribe(self._callback)
        self._queue.join()
        self._stopping.set()
        if self._thread:
            self._thread.join(timeout=10)
            if self._thread.is_alive():
                log.error("outbox writer did not stop before timeout")

    def _on_event(self, event):
        if event.topic not in {"violation.detected", "violation.enriched", "system.heartbeat"}:
            return
        try:
            self._queue.put_nowait(event)
        except Exception:
            log.exception("could not enqueue %s for the outbox writer", event.topic)

    def _run(self):
        conn = self.database.connection()
        try:
            while not self._stopping.is_set() or not self._queue.empty():
                try:
                    batch = [self._queue.get(timeout=0.1)]
                except queue.Empty:
                    continue
                while len(batch) < 100:
                    try:
                        batch.append(self._queue.get_nowait())
                    except queue.Empty:
                        break
                try:
                    for event in batch:
                        try:
                            item = self._serialize_event(event)
                            if item:
                                conn.execute("SAVEPOINT outbox_item")
                                try:
                                    self.repository.enqueue(conn, *item, now=self.clock.now())
                                    conn.execute("RELEASE SAVEPOINT outbox_item")
                                except Exception:
                                    conn.execute("ROLLBACK TO SAVEPOINT outbox_item")
                                    conn.execute("RELEASE SAVEPOINT outbox_item")
                                    log.exception("could not write event to telemetry outbox")
                        except Exception:
                            log.exception("could not serialize event for telemetry outbox")
                    conn.commit()
                except Exception:
                    conn.rollback()
                    log.exception("could not commit telemetry outbox batch")
                finally:
                    for _ in batch:
                        self._queue.task_done()
        finally:
            conn.close()

    def _serialize_event(self, event):
        payload = dict(event.payload)
        if event.topic in {"violation.detected", "violation.enriched"}:
            violation_id = str(payload.get("violation_id") or payload.get("id") or "")
            if not violation_id:
                log.error("ignoring %s without violation id", event.topic)
                return None
            if event.topic == "violation.enriched":
                payload["event"] = "enriched"
            payload.setdefault("evidence_ref", f"violation/{violation_id}")
            # The cloud requires payload["id"]; the enriched event only carries "violation_id".
            payload.setdefault("id", violation_id)
            return "violation", payload, violation_id
        heartbeat_id = str(payload.get("heartbeat_id") or uuid.uuid4().hex)
        payload.setdefault("gateway_id", self.gateway_id)
        payload["heartbeat_id"] = heartbeat_id
        return "heartbeat", payload, f"{self.gateway_id}:heartbeat:{heartbeat_id}"

    def status(self):
        with self._lock:
            dropped = self._dropped
        return {"queue_depth": self._queue.qsize(), "queue_dropped": dropped,
                "running": bool(self._thread and self._thread.is_alive())}


class OutboxService:
    def __init__(self, database: Database, repository: SQLiteOutboxRepository,
                 cloud_client: CloudClient, clock, bus=None, batch_size: int = 20,
                 max_backoff_s: float = 60, rng=None, poll_s: float = 0.1):
        self.database, self.repository = database, repository
        self.cloud_client, self.clock, self.bus = cloud_client, clock, bus
        self.batch_size = max(1, int(batch_size))
        self.max_backoff_s = max(1.0, float(max_backoff_s))
        self._rng = rng or random.Random()
        self.poll_s = max(0.01, float(poll_s))
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._online = None
        self._last_backlog = None
        self._sent = 0
        self._failed = 0
        self._parked = 0
        self._last_error = None

    @staticmethod
    def backoff_s(attempt: int, max_backoff_s: float = 60,
                  rng=None) -> float:
        """Exponential retry delay with symmetric +/-20% jitter; first retry is ~1s."""
        rng = rng or random
        base = min(max(1.0, float(max_backoff_s)), 2 ** max(0, int(attempt) - 1))
        return min(float(max_backoff_s), base * rng.uniform(0.8, 1.2))

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self.database.migrate()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="outbox-drain", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)
            if self._thread.is_alive():
                log.error("outbox drain worker did not stop before timeout")

    def _run(self):
        while not self._stop.is_set():
            if self.drain_once() == 0:
                self._stop.wait(self.poll_s)

    def drain_once(self) -> int:
        conn = self.database.connection()
        try:
            items = self.repository.ready(conn, self.clock.now(), self.batch_size)
        finally:
            conn.close()
        if not items:
            self._publish_sync(online=self._online if self._online is not None else True)
            return 0
        try:
            results = self.cloud_client.send(items)
            result_by_id = {int(result.id): result for result in results}
            transport_online = not results or any(
                200 <= result.status_code < 500 or result.status_code == 429
                for result in results
            )
        except Exception as exc:
            log.exception("cloud delivery batch failed")
            result_by_id = {int(item["id"]): CloudItemResult(int(item["id"]), 503, str(exc))
                            for item in items}
            transport_online = False

        conn = self.database.connection()
        processed = 0
        now = self.clock.now()
        try:
            for item in items:
                result = result_by_id.get(int(item["id"]),
                                          CloudItemResult(int(item["id"]), 503,
                                                          "missing per-item cloud result"))
                if 200 <= result.status_code < 300:
                    self.repository.record_result(conn, item["id"], now, sent=True)
                    with self._lock:
                        self._sent += 1
                elif result.status_code >= 400 and result.status_code < 500 and result.status_code != 429:
                    self.repository.record_result(conn, item["id"], now, sent=False,
                                                   error=result.error or f"HTTP {result.status_code}",
                                                   parked=True)
                    with self._lock:
                        self._parked += 1
                        self._last_error = result.error
                else:
                    row_attempt = int(item["attempts"]) + 1
                    delay = self.backoff_s(row_attempt, self.max_backoff_s, self._rng)
                    self.repository.record_result(
                        conn, item["id"], now, sent=False,
                        next_attempt_at=now + delay,
                        error=result.error or f"HTTP {result.status_code}",
                    )
                    with self._lock:
                        self._failed += 1
                        self._last_error = result.error or f"HTTP {result.status_code}"
                processed += 1
            conn.commit()
        except Exception:
            conn.rollback()
            log.exception("failed updating outbox delivery results")
            raise
        finally:
            conn.close()
        self._publish_sync(online=transport_online)
        return processed

    def _backlog(self) -> int:
        conn = self.database.connection()
        try:
            return self.repository.count(conn)
        finally:
            conn.close()

    def _publish_sync(self, online: bool):
        if self.bus is None:
            return
        backlog = self._backlog()
        with self._lock:
            state = (bool(online), backlog)
            if state == (self._online, self._last_backlog):
                return
            self._online, self._last_backlog = state
        self.bus.publish("cloud.sync", {
            "online": bool(online), "backlog": backlog, "ts": self.clock.now(),
        }, source="outbox")

    def status(self) -> dict:
        backlog = self._backlog()
        with self._lock:
            return {"online": self._online, "backlog": backlog, "sent": self._sent,
                    "failed": self._failed, "parked": self._parked,
                    "last_error": self._last_error,
                    "running": bool(self._thread and self._thread.is_alive())}


class HeartbeatService:
    def __init__(self, bus, clock, camera, vision, power, outbox_writer,
                 outbox_service, interval_s: float = 10, gateway_id: str = "gateway0"):
        self.bus, self.clock = bus, clock
        self.camera, self.vision, self.power = camera, vision, power
        self.outbox_writer, self.outbox_service = outbox_writer, outbox_service
        self.interval_s = max(0.1, float(interval_s))
        self.gateway_id = gateway_id
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="gateway-heartbeat", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def publish_once(self):
        camera_status = self.camera.status() if self.camera else {}
        vision_status = self.vision.status() if self.vision else {}
        latency_stats = vision_status.get("latency_ms") or {}
        if "total" in latency_stats:
            latency_p95 = (latency_stats.get("total") or {}).get("p95")
        else:
            latency_p95 = latency_stats.get("p95")
        power_status = self.power.status() if self.power else {}
        writer_status = self.outbox_writer.status() if self.outbox_writer else {}
        outbox_status = self.outbox_service.status() if self.outbox_service else {}
        payload = {
            "heartbeat_id": uuid.uuid4().hex,
            "gateway_id": self.gateway_id,
            "ts": self.clock.now(),
            "camera_fps": camera_status.get("fps"),
            "vision_latency_p95_ms": latency_p95,
            "queue_depths": {
                "vision": vision_status.get("queue_size", vision_status.get("queue_depth", 0)),
                "outbox_writer": writer_status.get("queue_depth", 0),
                "outbox": outbox_status.get("backlog", 0),
            },
            "drops": {
                "vision": vision_status.get("queue_drops",
                                            vision_status.get("frames_dropped", 0)),
                "outbox_writer": writer_status.get("queue_dropped", 0),
            },
            "power": power_status,
            "outbox_size": outbox_status.get("backlog", 0),
        }
        return self.bus.publish("system.heartbeat", payload, source="heartbeat")

    def _run(self):
        while not self._stop.wait(self.interval_s):
            try:
                self.publish_once()
            except Exception:
                log.exception("heartbeat publication failed")

    def status(self):
        return {"interval_s": self.interval_s,
                "running": bool(self._thread and self._thread.is_alive())}
