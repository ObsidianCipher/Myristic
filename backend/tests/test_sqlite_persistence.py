import sqlite3
import threading
import time

from app.db.sqlite import Database, SQLiteViolationRepository
from app.services.db_logger import DbLogger
from app.services.event_bus import EventBus


class Clock:
    def now(self):
        return 1000.0

    def epoch_ms(self):
        return 1_000_000


class EvidenceStore:
    def get(self, _violation_id):
        return None


def payload(violation_id="v1", ts=10):
    return {
        "id": violation_id,
        "type": "red_light_jump",
        "camera_id": "cam0",
        "track_id": 7,
        "ts": ts,
        "detected_ts": ts + 0.1,
        "vehicle_class": "car",
        "bbox": [1, 2, 3, 4],
        "trajectory": [],
        "zone_ids": ["stop"],
        "light_context": {"state": "red", "red_elapsed_s": 1.0},
        "score": 0.9,
    }


def test_migrations_are_idempotent_and_upgrade_partial_schema(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE violations(id TEXT PRIMARY KEY, ts REAL)")
    conn.execute("INSERT INTO violations VALUES('old', 1)")
    conn.commit()
    conn.close()
    db = Database(path)
    db.migrate()
    db.migrate()
    conn = db.connection()
    try:
        assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == 2
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='telemetry_outbox'"
        ).fetchone() is not None
        assert conn.execute("SELECT type FROM violations WHERE id='old'").fetchone()[0] == "unknown"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert [row[1] for row in conn.execute("PRAGMA table_info(violations)")].count("plate_text") == 1
    finally:
        conn.close()


def test_repository_filters_pagination_and_verified_plate_policy(tmp_path):
    db = Database(tmp_path / "repo.db")
    db.migrate()
    repo = SQLiteViolationRepository()
    conn = db.connection()
    try:
        repo.upsert(conn, {**payload("v1", 10), "plate_text": "RAW", "plate_status": "unverified"}, 100)
        repo.upsert(conn, payload("v2", 20), 100)
        repo.enrich(conn, {"violation_id": "v1", "plate": "RAW", "plate_status": "unverified"})
        repo.enrich(conn, {"violation_id": "v2",
                           "plate": {"status": "verified", "text": "ABC123",
                                     "confidence": 0.98}})
        conn.commit()
        assert repo.get(conn, "v1")["plate_text"] is None
        assert repo.get(conn, "v2")["plate_text"] == "ABC123"
        assert [v["id"] for v in repo.list(conn, limit=1)] == ["v2"]
        assert [v["id"] for v in repo.list(conn, limit=10, offset=1)] == ["v1"]
        assert [v["id"] for v in repo.list(conn, limit=10, since=15, until=25,
                                           plate_status="verified")] == ["v2"]
        try:
            conn.execute("INSERT INTO evidence VALUES ('missing', 'snapshot', 0, x'00')")
            assert False, "foreign key should reject evidence without a violation"
        except sqlite3.IntegrityError:
            pass
    finally:
        conn.close()


def test_db_logger_persists_bus_events_and_flushes_in_order(tmp_path):
    clock = Clock()
    bus = EventBus(clock)
    db = Database(tmp_path / "events.db")
    repo = SQLiteViolationRepository()
    logger = DbLogger(bus, db, repo, EvidenceStore(), clock, batch_ms=10)
    bus.start()
    logger.start()
    bus.publish("violation.detected", payload("first"), source="test")
    bus.publish("violation.enriched", {"violation_id": "first", "plate": "X1",
                                       "plate_status": "verified"}, source="test")
    bus.publish("announce.queued", {"announcement_id": "a1", "violation_id": "first",
                                    "language": "hi", "text": "notice"}, source="test")
    bus.publish("announce.played", {"announcement_id": "a1", "violation_id": "first",
                                    "language": "hi", "text": "notice"}, source="test")
    deadline = time.monotonic() + 2
    while logger.status()["rows_written"] < 4 and time.monotonic() < deadline:
        time.sleep(0.01)
    logger.stop()
    bus.stop()
    conn = db.connection()
    try:
        row = repo.get(conn, "first")
        announcements = conn.execute("SELECT status FROM announcements ORDER BY queued_ts, rowid").fetchall()
        assert row["plate_text"] == "X1"
        assert row["announce_status"] == "played"
        assert [item[0] for item in announcements] == ["played"]
        assert logger.status()["rows_written"] == 4
    finally:
        conn.close()


def test_evidence_and_retention_keep_violation_metadata(tmp_path):
    db = Database(tmp_path / "retention.db")
    db.migrate()
    repo = SQLiteViolationRepository()
    conn = db.connection()
    try:
        repo.upsert(conn, payload(), now=10)
        repo.write_evidence(conn, "v1", b"snapshot", [b"old", b"new"])
        conn.commit()
        repo.prune(conn, now=20, retention_days=30, max_evidence_bytes=5)
        conn.commit()
        assert repo.get(conn, "v1") is not None
        assert repo.get_evidence(conn, "v1", "snapshot") is None
        assert repo.get_evidence(conn, "v1", "clip_frame") == [b"new"]
        repo.prune(conn, now=10 + 31 * 86400, retention_days=30,
                   max_evidence_bytes=100)
        conn.commit()
        assert repo.get(conn, "v1") is None
    finally:
        conn.close()


def test_violations_api_falls_back_to_persisted_rows(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.violations import router
    from app.deps import (get_evidence_store, get_sqlite_database,
                          get_violation_repository, get_violation_service)

    class HotCache:
        def get(self, _violation_id):
            return None

        def recent(self, *_args):
            return []

    db = Database(tmp_path / "api.db")
    db.migrate()
    repository = SQLiteViolationRepository()
    conn = db.connection()
    try:
        repository.upsert(conn, payload("persisted"), now=100)
        repository.write_evidence(conn, "persisted", b"jpeg", [b"frame"])
        repository.upsert(conn, payload("pending"), now=100)
        conn.commit()
    finally:
        conn.close()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_violation_service] = HotCache
    app.dependency_overrides[get_evidence_store] = lambda: EvidenceStore()
    app.dependency_overrides[get_sqlite_database] = lambda: db
    app.dependency_overrides[get_violation_repository] = lambda: repository
    client = TestClient(app)
    assert client.get("/violations/persisted").json()["id"] == "persisted"
    assert client.get("/violations/persisted/snapshot.jpg").content == b"jpeg"
    assert b"frame" in client.get("/violations/persisted/clip.mjpeg").content
    assert client.get("/violations/pending/snapshot.jpg").status_code == 503
    assert [item["id"] for item in client.get("/violations?limit=1&offset=1").json()["violations"]] == [
        "pending"
    ]
    assert client.get("/violations/missing").status_code == 404


def test_violations_api_keeps_db_enrichment_when_hot_cache_hits(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.violations import router
    from app.deps import (get_evidence_store, get_sqlite_database,
                          get_violation_repository, get_violation_service)

    class HotViolation:
        def to_payload(self):
            return {**payload("hot"), "status": "pending_enrichment"}

    class HotCache:
        def get(self, _violation_id):
            return HotViolation()

        def recent(self, *_args):
            return [HotViolation()]

    db = Database(tmp_path / "hot-api.db")
    db.migrate()
    repository = SQLiteViolationRepository()
    conn = db.connection()
    try:
        repository.upsert(conn, payload("hot"), now=100)
        repository.enrich(conn, {"violation_id": "hot",
                                 "plate": {"status": "verified", "text": "ABC123"}})
        conn.commit()
    finally:
        conn.close()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_violation_service] = HotCache
    app.dependency_overrides[get_evidence_store] = lambda: EvidenceStore()
    app.dependency_overrides[get_sqlite_database] = lambda: db
    app.dependency_overrides[get_violation_repository] = lambda: repository
    client = TestClient(app)
    assert client.get("/violations/hot").json()["plate_text"] == "ABC123"
    assert client.get("/violations?plate_status=verified").json()["violations"][0][
        "plate_text"
    ] == "ABC123"


def test_restart_persistence(tmp_path):
    path = tmp_path / "restart.db"
    first_db = Database(path)
    first_db.migrate()
    repo = SQLiteViolationRepository()
    conn = first_db.connection()
    repo.upsert(conn, payload("restart"), now=100)
    repo.write_evidence(conn, "restart", b"snapshot", [b"frame"])
    conn.commit()
    conn.close()
    first_db.close()

    second_db = Database(path)
    second_db.migrate()
    conn = second_db.connection()
    try:
        assert repo.get(conn, "restart")["id"] == "restart"
        assert repo.get_evidence(conn, "restart", "snapshot") == [b"snapshot"]
        assert repo.get_evidence(conn, "restart", "clip_frame") == [b"frame"]
    finally:
        conn.close()
        second_db.close()


def test_db_logger_event_callback_only_enqueues(tmp_path):
    class SlowRepository(SQLiteViolationRepository):
        entered = threading.Event()

        def upsert(self, conn, event_payload, now):
            self.entered.set()
            time.sleep(0.2)
            super().upsert(conn, event_payload, now)

    clock = Clock()
    bus = EventBus(clock)
    repo = SlowRepository()
    logger = DbLogger(bus, Database(tmp_path / "slow.db"), repo, EvidenceStore(),
                      clock, batch_ms=5)
    bus.start()
    logger.start()
    started = time.monotonic()
    bus.publish("violation.detected", payload(), source="test")
    duration = time.monotonic() - started
    assert duration < 0.05
    assert repo.entered.wait(1)
    logger.stop()
    bus.stop()


def test_db_logger_recovers_after_repository_error_and_persists_completed_evidence(tmp_path):
    class Evidence:
        snapshot_jpeg = b"snapshot"
        clip_frames = [b"clip"]
        complete = True

    class Store:
        def get(self, violation_id):
            return Evidence() if violation_id == "second" else None

    class FailingOnceRepository(SQLiteViolationRepository):
        failed = False

        def upsert(self, conn, event_payload, now):
            if not self.failed:
                self.failed = True
                raise sqlite3.OperationalError("simulated disk error")
            return super().upsert(conn, event_payload, now)

    clock = Clock()
    bus = EventBus(clock)
    db = Database(tmp_path / "recovery.db")
    repo = FailingOnceRepository()
    logger = DbLogger(bus, db, repo, Store(), clock, batch_ms=5)
    bus.start()
    logger.start()
    bus.publish("violation.detected", payload("first"), source="test")
    deadline = time.monotonic() + 2
    while logger.status()["errors"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    bus.publish("violation.detected", payload("second"), source="test")
    deadline = time.monotonic() + 2
    while logger.status()["rows_written"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    logger.stop()
    bus.stop()
    conn = db.connection()
    try:
        assert logger.status()["errors"] == 1
        assert repo.get(conn, "first") is None
        assert repo.get(conn, "second")["evidence_status"] == "complete"
        assert repo.get_evidence(conn, "second", "snapshot") == [b"snapshot"]
        assert repo.get_evidence(conn, "second", "clip_frame") == [b"clip"]
    finally:
        conn.close()
