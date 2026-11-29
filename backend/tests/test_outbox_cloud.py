import json
import random
import threading
import time
from dataclasses import replace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.cloud import api_key_matches, router
from app.db.cloud_store import CloudStore
from app.db.sqlite import Database, SQLiteOutboxRepository
from app.services.event_bus import EventBus
from app.services.outbox_service import (
    CloudItemResult,
    HeartbeatService,
    LoopbackCloudClient,
    OutboxService,
    OutboxWriter,
)


class Clock:
    def __init__(self, value=100.0):
        self.value = value

    def now(self):
        return self.value

    def epoch_ms(self):
        return int(self.value * 1000)


class FixedRng:
    def __init__(self, multiplier=1.0):
        self.multiplier = multiplier

    def uniform(self, low, high):
        assert low <= self.multiplier <= high
        return self.multiplier


def make_outbox(tmp_path, clock=None, client=None, bus=None, rng=None, batch=20):
    clock = clock or Clock()
    db = Database(tmp_path / "edge.db")
    db.migrate()
    repo = SQLiteOutboxRepository()
    client = client or LoopbackCloudClient(CloudStore(str(tmp_path / "cloud.db")), clock)
    if isinstance(client, LoopbackCloudClient):
        client.store.migrate()
    service = OutboxService(db, repo, client, clock, bus, batch_size=batch,
                            max_backoff_s=60, rng=rng or FixedRng())
    return db, repo, service, client, clock


def enqueue(repo, db, clock, key, kind="violation", payload=None):
    conn = db.connection()
    try:
        repo.enqueue(conn, kind, payload or {"id": key}, key, clock.now())
        conn.commit()
    finally:
        conn.close()


def get_rows(db):
    conn = db.connection()
    try:
        return [dict(row) for row in conn.execute(
            "SELECT * FROM telemetry_outbox ORDER BY id"
        )]
    finally:
        conn.close()


def test_backoff_schedule_cap_and_jitter_bounds():
    assert OutboxService.backoff_s(1, 60, FixedRng(1.0)) == 1
    assert OutboxService.backoff_s(2, 60, FixedRng(0.8)) == 1.6
    assert OutboxService.backoff_s(8, 60, FixedRng(1.2)) == 60
    assert OutboxService.backoff_s(20, 60, FixedRng(0.8)) == 48


def test_offline_backlog_recovers_idempotently_and_in_order(tmp_path):
    db, repo, service, client, clock = make_outbox(tmp_path)
    for i in range(3):
        enqueue(repo, db, clock, f"v{i}", payload={"id": f"v{i}", "sequence": i})
    client.set_online(False)
    assert service.drain_once() == 3
    failed_rows = get_rows(db)
    assert all(row["attempts"] == 1 and row["sent_at"] is None for row in failed_rows)
    assert all(row["next_attempt_at"] > clock.now() for row in failed_rows)

    clock.value = 200
    client.set_online(True)
    assert service.drain_once() == 3
    stored = client.store.list_violations(10, 0)
    assert sorted(row["payload"]["sequence"] for row in stored) == [0, 1, 2]
    assert client.store.stats()["items"] == 3

    repeated = get_rows(db)
    replay = [{"id": row["id"], "kind": row["kind"],
               "idempotency_key": row["idempotency_key"],
               "payload": {"id": row["idempotency_key"]}}
              for row in repeated]
    client.store.ingest(replay, clock.now())
    assert client.store.stats()["items"] == 3


def test_same_key_rows_are_delivered_in_order(tmp_path):
    db, repo, service, _, clock = make_outbox(tmp_path)
    enqueue(repo, db, clock, "same", payload={"id": "same", "event": "detected"})
    enqueue(repo, db, clock, "same", payload={"id": "same", "event": "enriched"})
    conn = db.connection()
    try:
        ready = repo.ready(conn, clock.now(), 20)
        assert [item["payload"]["event"] for item in ready] == ["detected"]
        repo.record_result(conn, ready[0]["id"], clock.now(), sent=True)
        conn.commit()
        ready = repo.ready(conn, clock.now(), 20)
        assert [item["payload"]["event"] for item in ready] == ["enriched"]
    finally:
        conn.close()


class PartialClient:
    def __init__(self):
        self.results = []
        self.sent_batches = []

    def send(self, batch):
        self.sent_batches.append([item["id"] for item in batch])
        return [self.results.pop(0)(item) for item in batch]


def test_partial_failures_retry_only_failed_and_park_permanent(tmp_path):
    clock = Clock()
    client = PartialClient()
    db, repo, service, _, clock = make_outbox(tmp_path, clock, client)
    for key in ("a", "b", "c"):
        enqueue(repo, db, clock, key)
    client.results = [
        lambda item: CloudItemResult(item["id"], 200),
        lambda item: CloudItemResult(item["id"], 503, "offline"),
        lambda item: CloudItemResult(item["id"], 422, "invalid"),
    ]
    assert service.drain_once() == 3
    rows = get_rows(db)
    assert rows[0]["sent_at"] == clock.now()
    assert rows[1]["attempts"] == 1 and rows[1]["next_attempt_at"] > clock.now()
    assert rows[2]["parked"] == 1
    clock.value = 200
    client.results = [lambda item: CloudItemResult(item["id"], 200)]
    assert service.drain_once() == 1
    assert client.sent_batches[-1] == [rows[1]["id"]]
    final = get_rows(db)
    assert final[1]["sent_at"] == clock.now()
    assert final[2]["sent_at"] is None and final[2]["parked"] == 1


def test_outbox_writer_enqueues_violation_enrichment_and_heartbeat(tmp_path):
    clock = Clock()
    bus = EventBus(clock)
    db = Database(tmp_path / "writer.db")
    db.migrate()
    writer = OutboxWriter(bus, db, SQLiteOutboxRepository(), clock, "edge-7")
    bus.start()
    writer.start()
    bus.publish("violation.detected", {"id": "v1", "type": "red_light_jump"}, "test")
    bus.publish("violation.enriched", {"violation_id": "v1", "plate_status": "verified"}, "test")
    bus.publish("system.heartbeat", {"heartbeat_id": "h1"}, "test")
    deadline = time.monotonic() + 2
    while writer._queue.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.01)
    writer.stop()
    bus.stop()
    rows = get_rows(db)
    assert [row["kind"] for row in rows] == ["violation", "violation", "heartbeat"]
    assert rows[0]["idempotency_key"] == rows[1]["idempotency_key"] == "v1"
    assert rows[0]["payload_json"].find("evidence_ref") >= 0
    assert "edge-7" in rows[2]["payload_json"]


def test_every_outbox_violation_row_is_accepted_by_the_cloud(tmp_path):
    """The enriched event carries violation_id, not id. It used to be parked forever with
    'violation payload requires id', so the cloud never got the plate or colour."""
    from app.db.cloud_store import CloudStore
    clock = Clock()
    bus = EventBus(clock)
    db = Database(tmp_path / "accepted.db")
    db.migrate()
    writer = OutboxWriter(bus, db, SQLiteOutboxRepository(), clock, "edge-7")
    bus.start()
    writer.start()
    bus.publish("violation.detected", {"id": "v1", "type": "red_light_jump"}, "test")
    bus.publish("violation.enriched", {"violation_id": "v1", "plate_status": "verified",
                                       "body_colour": "blue"}, "test")
    deadline = time.monotonic() + 2
    while writer._queue.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.01)
    writer.stop()
    bus.stop()
    rows = [r for r in get_rows(db) if r["kind"] == "violation"]
    assert len(rows) == 2
    cloud = CloudStore(tmp_path / "cloud.db")
    cloud.migrate()
    items = [{"id": i, "idempotency_key": r["idempotency_key"], "kind": r["kind"],
              "payload": json.loads(r["payload_json"])} for i, r in enumerate(rows)]
    assert [x["status"] for x in cloud.ingest(items, now=1.0)] == [200, 200]
    merged = cloud.list_violations(10, 0)
    assert len(merged) == 1
    assert merged[0]["payload"]["type"] == "red_light_jump"      # from the detected event
    assert merged[0]["payload"]["plate_status"] == "verified"    # merged in from the enriched event
    assert merged[0]["payload"]["body_colour"] == "blue"


def test_slow_outbox_storage_does_not_block_bus_publishers(tmp_path):
    clock = Clock()
    bus = EventBus(clock)
    db = Database(tmp_path / "slow-writer.db")
    db.migrate()
    started = threading.Event()
    release = threading.Event()
    delegate = SQLiteOutboxRepository()

    class SlowRepository:
        def enqueue(self, *args, **kwargs):
            started.set()
            assert release.wait(2)
            return delegate.enqueue(*args, **kwargs)

    writer = OutboxWriter(bus, db, SlowRepository(), clock)
    bus.start()
    writer.start()
    bus.publish("violation.detected", {"id": "v1"}, "test")
    assert started.wait(1)
    before = time.monotonic()
    bus.publish("violation.detected", {"id": "v2"}, "test")
    assert time.monotonic() - before < 0.01
    release.set()
    writer.stop()
    bus.stop()
    assert len(get_rows(db)) == 2


def test_heartbeat_payload_and_cloud_sync_transitions(tmp_path):
    clock = Clock()
    bus = EventBus(clock)
    sync_events = []
    bus.subscribe("cloud.sync", lambda event: sync_events.append(event.payload))
    db, repo, service, client, clock = make_outbox(tmp_path, clock, bus=bus)
    bus.start()
    enqueue(repo, db, clock, "v1")
    client.set_online(False)
    service.drain_once()
    service.drain_once()
    deadline = time.monotonic() + 1  # the bus delivers on its own thread: wait, like the second event below
    while not sync_events and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)  # leave room for a wrongly published duplicate to show up
    assert len(sync_events) == 1
    clock.value += 10
    client.set_online(True)
    service.drain_once()
    deadline = time.monotonic() + 1
    while len(sync_events) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [(event["online"], event["backlog"]) for event in sync_events] == [(False, 1), (True, 0)]

    class Status:
        def __init__(self, value):
            self.value = value

        def status(self):
            return self.value

    heartbeat = HeartbeatService(
        bus, clock, Status({"fps": 12}), Status({
            "latency_ms": {"total": {"p95": 45}}, "queue_size": 2, "queue_drops": 3,
        }), Status({"running": True}), Status({"queue_depth": 4, "queue_dropped": 1}),
        Status({"backlog": 5}), interval_s=10, gateway_id="edge-7",
    )
    event = heartbeat.publish_once()
    assert event.payload["gateway_id"] == "edge-7"
    assert event.payload["camera_fps"] == 12
    assert event.payload["vision_latency_p95_ms"] == 45
    assert event.payload["queue_depths"] == {"vision": 2, "outbox_writer": 4, "outbox": 5}
    assert event.payload["drops"] == {"vision": 3, "outbox_writer": 1}
    bus.stop()


def test_restart_unsent_outbox_rows_survive_and_drain(tmp_path):
    path = tmp_path / "restart.db"
    clock = Clock()
    first = Database(path)
    first.migrate()
    first_repo = SQLiteOutboxRepository()
    enqueue(first_repo, first, clock, "persisted")
    first.close()
    second = Database(path)
    second.migrate()
    repo = SQLiteOutboxRepository()
    cloud_store = CloudStore(str(tmp_path / "restart-cloud.db"))
    cloud_store.migrate()
    client = LoopbackCloudClient(cloud_store, clock)
    service = OutboxService(second, repo, client, clock)
    assert service.status()["backlog"] == 1
    assert service.drain_once() == 1
    assert client.store.stats()["items"] == 1
    second.close()


def test_cloud_api_auth_batch_validation_and_evidence_limits(tmp_path, monkeypatch):
    import app.api.cloud as cloud_api

    monkeypatch.setattr(
        cloud_api, "settings", replace(cloud_api.settings, cloud_api_key="test-secret")
    )
    store = CloudStore(str(tmp_path / "cloud-api.db"))
    store.migrate()
    app = FastAPI()
    app.include_router(router)
    from app.deps import get_cloud_store, get_loopback_cloud_client
    app.dependency_overrides[get_cloud_store] = lambda: store
    loopback = LoopbackCloudClient(store, Clock())
    app.dependency_overrides[get_loopback_cloud_client] = lambda: loopback
    client = TestClient(app)
    assert api_key_matches("test-secret", "test-secret")
    assert not api_key_matches("wrong", "test-secret")
    assert client.post("/cloud/ingest", json=[]).status_code == 401
    assert client.post("/cloud/sim/offline", json={"offline": True},
                       headers={"X-Api-Key": "test-secret"}).status_code == 200
    assert not loopback.online
    assert client.post("/cloud/sim/offline", json={"offline": False},
                       headers={"X-Api-Key": "test-secret"}).status_code == 200
    assert loopback.online
    assert client.post("/cloud/sim/offline", json={"offline": "yes"},
                       headers={"X-Api-Key": "test-secret"}).status_code == 422
    headers = {"X-Api-Key": "test-secret"}
    assert client.post("/cloud/ingest", json=[], headers=headers).status_code == 200
    invalid = client.post("/cloud/ingest", json=[{}, None], headers=headers)
    assert invalid.status_code == 422
    assert [result["status"] for result in invalid.json()["results"]] == [422, 422]
    assert client.post("/cloud/ingest", json=[{}] * 101, headers=headers).status_code == 413
    assert client.post("/cloud/ingest", json=[], headers={"X-Api-Key": "wrong"}).status_code == 401
    item = {"id": 1, "kind": "violation", "idempotency_key": "v1",
            "payload": {"id": "v1", "type": "red_light_jump"}}
    assert client.post("/cloud/ingest", json=[item], headers=headers).status_code == 200
    enriched = {**item, "id": 2, "payload": {"id": "v1", "plate_status": "verified"}}
    assert client.post("/cloud/ingest", json=[enriched], headers=headers).status_code == 200
    stored = client.get("/cloud/violations", headers=headers).json()["violations"][0]
    assert stored["payload"] == {
        "id": "v1", "type": "red_light_jump", "plate_status": "verified",
    }
    assert client.put("/cloud/evidence/v1/snapshot", content=b"x",
                      headers={**headers, "Content-Type": "text/plain"}).status_code == 415
    oversize = client.put(
        "/cloud/evidence/v1/snapshot", content=b"x" * (10 * 1024 * 1024 + 1),
        headers={**headers, "Content-Type": "image/jpeg"},
    )
    assert oversize.status_code == 413
    assert client.put("/cloud/evidence/v1/snapshot", content=b"jpeg",
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 200
    assert client.put("/cloud/evidence/missing/snapshot", content=b"jpeg",
                      headers={**headers, "Content-Type": "image/jpeg"}).status_code == 404
    assert client.put("/cloud/evidence/v1/snapshot", content=b"",
                      headers={**headers, "Content-Type": "image/jpeg",
                               "Content-Length": "not-an-integer"}).status_code == 400
    assert client.get("/cloud/violations", headers=headers).json()["violations"][0]["id"] == "v1"
    assert client.get("/cloud/stats", headers=headers).json()["items"] == 1
