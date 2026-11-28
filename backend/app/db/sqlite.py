"""SQLite connection setup, ordered migrations, and repositories."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Optional, Protocol

def connect(path: str | os.PathLike, busy_timeout_ms: int = 5000) -> sqlite3.Connection:
    path = str(path)
    if path != ":memory:" and not path.startswith("file:"):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=busy_timeout_ms / 1000, uri=path.startswith("file:"))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


class Database:
    """Keeps a shared in-memory database alive when path is ':memory:'."""

    def __init__(self, path: str | os.PathLike, busy_timeout_ms: int = 5000):
        self.path = str(path)
        self.busy_timeout_ms = busy_timeout_ms
        self._memory_uri = f"file:myristic-{uuid.uuid4().hex}?mode=memory&cache=shared"
        self._keeper: Optional[sqlite3.Connection] = None
        self._lock = threading.Lock()

    def connection(self) -> sqlite3.Connection:
        path = self._memory_uri if self.path == ":memory:" else self.path
        conn = connect(path, self.busy_timeout_ms)
        if self.path == ":memory:":
            with self._lock:
                if self._keeper is None:
                    self._keeper = connect(path, self.busy_timeout_ms)
        return conn

    def migrate(self) -> None:
        conn = self.connection()
        try:
            run_migrations(conn)
        finally:
            conn.close()

    def close(self) -> None:
        with self._lock:
            if self._keeper is not None:
                self._keeper.close()
                self._keeper = None


def _migration_1(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS violations (
            id TEXT PRIMARY KEY,
            ts REAL NOT NULL,
            detected_ts REAL NOT NULL,
            camera_id TEXT NOT NULL,
            type TEXT NOT NULL,
            track_id INTEGER NOT NULL,
            vehicle_class TEXT NOT NULL,
            body_colour TEXT,
            rider_colour TEXT,
            plate_text TEXT,
            plate_status TEXT NOT NULL DEFAULT 'unverified',
            plate_conf REAL,
            light_state TEXT,
            red_elapsed_s REAL,
            score REAL,
            announced_lang TEXT,
            announced_text TEXT,
            announce_status TEXT,
            latencies_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS evidence (
            violation_id TEXT NOT NULL REFERENCES violations(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('snapshot', 'clip_frame')),
            idx INTEGER NOT NULL,
            jpeg BLOB NOT NULL,
            PRIMARY KEY (violation_id, kind, idx)
        );
        CREATE TABLE IF NOT EXISTS announcements (
            id TEXT PRIMARY KEY,
            violation_id TEXT REFERENCES violations(id) ON DELETE SET NULL,
            lang TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            queued_ts REAL NOT NULL,
            played_ts REAL,
            reason TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_announcements_violation ON announcements(violation_id, queued_ts);
    """)
    # These columns are part of the persisted API representation and can be added to
    # an earlier draft schema without rebuilding its rows.
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(violations)")}
    for name, declaration in (
        ("ts", "REAL NOT NULL DEFAULT 0"),
        ("detected_ts", "REAL NOT NULL DEFAULT 0"),
        ("camera_id", "TEXT NOT NULL DEFAULT 'cam0'"),
        ("type", "TEXT NOT NULL DEFAULT 'unknown'"),
        ("track_id", "INTEGER NOT NULL DEFAULT 0"),
        ("vehicle_class", "TEXT NOT NULL DEFAULT 'other'"),
        ("body_colour", "TEXT"),
        ("rider_colour", "TEXT"),
        ("plate_text", "TEXT"),
        ("plate_status", "TEXT NOT NULL DEFAULT 'unverified'"),
        ("plate_conf", "REAL"),
        ("light_state", "TEXT"),
        ("red_elapsed_s", "REAL"),
        ("score", "REAL"),
        ("announced_lang", "TEXT"),
        ("announced_text", "TEXT"),
        ("announce_status", "TEXT"),
        ("latencies_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("created_at", "REAL NOT NULL DEFAULT 0"),
        ("bbox_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("trajectory_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("zone_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("status", "TEXT NOT NULL DEFAULT 'pending_enrichment'"),
        ("evidence_status", "TEXT NOT NULL DEFAULT 'pending'"),
    ):
        if name not in existing:
            conn.execute(f"ALTER TABLE violations ADD COLUMN {name} {declaration}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_violations_ts ON violations(ts DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_violations_type_ts ON violations(type, ts DESC)")


def _migration_2(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS telemetry_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            created_at REAL NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL,
            sent_at REAL,
            last_error TEXT,
            parked INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_outbox_ready
            ON telemetry_outbox(parked, sent_at, next_attempt_at, created_at, id);
        CREATE INDEX IF NOT EXISTS idx_outbox_key_order
            ON telemetry_outbox(idempotency_key, sent_at, id);
    """)


MIGRATIONS = ((1, _migration_1), (2, _migration_2))


def run_migrations(conn: sqlite3.Connection) -> int:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
    current = int(row["version"]) if row else 0
    for version, migration in MIGRATIONS:
        if version <= current:
            continue
        migration(conn)
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version(version) VALUES (?)", (version,))
        conn.commit()
        current = version
    return current


class ViolationRepository(Protocol):
    def upsert(self, conn: sqlite3.Connection, payload: dict, now: float) -> None: ...
    def enrich(self, conn: sqlite3.Connection, payload: dict) -> None: ...
    def add_announcement(self, conn: sqlite3.Connection, event: dict, now: float) -> None: ...
    def write_evidence(self, conn: sqlite3.Connection, violation_id: str, snapshot: bytes,
                       frames: list[bytes]) -> None: ...
    def list(self, conn: sqlite3.Connection, *, limit: int, offset: int = 0,
             violation_type: Optional[str] = None, since: Optional[float] = None,
             until: Optional[float] = None, plate_status: Optional[str] = None) -> list[dict]: ...
    def get(self, conn: sqlite3.Connection, violation_id: str) -> Optional[dict]: ...
    def get_evidence(self, conn: sqlite3.Connection, violation_id: str,
                     kind: str) -> Optional[list[bytes]]: ...


class OutboxRepository(Protocol):
    def enqueue(self, conn: sqlite3.Connection, kind: str, payload: dict,
                idempotency_key: str, now: float) -> int: ...
    def ready(self, conn: sqlite3.Connection, now: float, limit: int) -> list[dict]: ...
    def record_result(self, conn: sqlite3.Connection, item_id: int, now: float,
                      *, sent: bool, next_attempt_at: float | None = None,
                      error: str | None = None, parked: bool = False) -> None: ...
    def count(self, conn: sqlite3.Connection, unsent_only: bool = True) -> int: ...


class SQLiteViolationRepository:
    def upsert(self, conn: sqlite3.Connection, payload: dict, now: float) -> None:
        light = payload.get("light_context") or {}
        plate_status, plate_text, plate_conf = self._plate_fields(payload)
        if plate_status != "verified":
            plate_text = None
        conn.execute("""
            INSERT INTO violations (
                id, ts, detected_ts, camera_id, type, track_id, vehicle_class,
                body_colour, rider_colour, plate_text, plate_status, plate_conf,
                light_state, red_elapsed_s, score, latencies_json, created_at,
                bbox_json, trajectory_json, zone_ids_json, status, evidence_status
            ) VALUES (
                :id, :ts, :detected_ts, :camera_id, :type, :track_id, :vehicle_class,
                :body_colour, :rider_colour, :plate_text, :plate_status, :plate_conf,
                :light_state, :red_elapsed_s, :score, :latencies_json, :created_at,
                :bbox_json, :trajectory_json, :zone_ids_json, :status, :evidence_status
            )
            ON CONFLICT(id) DO UPDATE SET
                ts=excluded.ts, detected_ts=excluded.detected_ts,
                camera_id=excluded.camera_id, type=excluded.type,
                track_id=excluded.track_id, vehicle_class=excluded.vehicle_class,
                light_state=excluded.light_state, red_elapsed_s=excluded.red_elapsed_s,
                score=excluded.score, bbox_json=excluded.bbox_json,
                trajectory_json=excluded.trajectory_json, zone_ids_json=excluded.zone_ids_json,
                status=excluded.status
        """, {
            "id": str(payload["id"]), "ts": float(payload["ts"]),
            "detected_ts": float(payload.get("detected_ts", now)),
            "camera_id": str(payload.get("camera_id", "cam0")),
            "type": str(payload["type"]), "track_id": int(payload["track_id"]),
            "vehicle_class": str(payload.get("vehicle_class", "other")),
            "body_colour": payload.get("body_colour"),
            "rider_colour": payload.get("rider_colour"), "plate_text": plate_text,
            "plate_status": plate_status,
            "plate_conf": plate_conf if plate_status == "verified" else None,
            "light_state": light.get("state"),
            "red_elapsed_s": light.get("red_elapsed_s"), "score": payload.get("score"),
            "latencies_json": json.dumps(payload.get("latencies", {}), allow_nan=False),
            "created_at": float(now),
            "bbox_json": json.dumps(payload.get("bbox", []), allow_nan=False),
            "trajectory_json": json.dumps(payload.get("trajectory", []), allow_nan=False),
            "zone_ids_json": json.dumps(payload.get("zone_ids", []), allow_nan=False),
            "status": str(payload.get("status", "pending_enrichment")),
            "evidence_status": "pending",
        })

    def enrich(self, conn: sqlite3.Connection, payload: dict) -> None:
        violation_id = payload.get("violation_id", payload.get("id"))
        if not violation_id:
            return
        status, plate_text, plate_conf = self._plate_fields(payload)
        if status != "verified":
            plate_text = None
            plate_conf = None
        attrs = payload.get("attributes") or {}
        body_colour = payload.get("body_colour", attrs.get("body_colour", attrs.get("colour")))
        conn.execute("""
            UPDATE violations SET
                body_colour=COALESCE(?, body_colour),
                rider_colour=COALESCE(?, rider_colour),
                plate_text=CASE WHEN ? = 'verified' THEN ? ELSE NULL END,
                plate_status=?, plate_conf=?, status=?
            WHERE id=?
        """, (body_colour,
              payload.get("rider_colour", attrs.get("rider_colour")),
              status, plate_text, status, plate_conf,
              payload.get("status", "enriched"), str(violation_id)))

    @staticmethod
    def _plate_fields(payload: dict) -> tuple[str, Optional[str], Optional[float]]:
        plate = payload.get("plate")
        if isinstance(plate, dict):
            status = str(plate.get("status", payload.get("plate_status", "unverified")))
            text = plate.get("text", plate.get("value", payload.get("plate_text")))
            confidence = plate.get("confidence", plate.get(
                "conf", payload.get("plate_conf", payload.get("plate_confidence"))
            ))
        else:
            status = str(payload.get("plate_status", "unverified"))
            text = payload.get("plate_text", plate)
            confidence = payload.get("plate_conf", payload.get("plate_confidence"))
        return status, str(text) if text is not None else None, confidence

    def add_announcement(self, conn: sqlite3.Connection, event: dict, now: float) -> None:
        payload = event["payload"]
        event_id = str(payload.get("announcement_id", event.get("id", "")))
        violation_id = payload.get("violation_id")
        topic = event["topic"]
        status = topic.removeprefix("announce.")
        lang = str(payload.get("language", payload.get("lang", "")))
        text = str(payload.get("text", ""))
        queued_ts = float(payload.get("queued_ts", event.get("ts", now)))
        played_ts = payload.get("played_ts", event.get("ts") if status == "played" else None)
        reason = payload.get("reason")
        conn.execute("""
            INSERT INTO announcements(id, violation_id, lang, text, status, queued_ts, played_ts, reason)
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                violation_id=COALESCE(excluded.violation_id, announcements.violation_id),
                lang=CASE WHEN excluded.lang='' THEN announcements.lang ELSE excluded.lang END,
                text=CASE WHEN excluded.text='' THEN announcements.text ELSE excluded.text END,
                status=excluded.status, played_ts=COALESCE(excluded.played_ts, announcements.played_ts),
                reason=COALESCE(excluded.reason, announcements.reason)
        """, (event_id, violation_id, lang, text, status, queued_ts, played_ts, reason))
        if violation_id:
            conn.execute("UPDATE violations SET announced_lang=COALESCE(?, announced_lang), "
                         "announced_text=COALESCE(?, announced_text), announce_status=? WHERE id=?",
                         (lang or None, text or None, status, str(violation_id)))

    def write_evidence(self, conn: sqlite3.Connection, violation_id: str,
                       snapshot: bytes, frames: list[bytes]) -> None:
        conn.execute("DELETE FROM evidence WHERE violation_id=?", (violation_id,))
        if snapshot:
            conn.execute("INSERT INTO evidence VALUES (?, 'snapshot', 0, ?)",
                         (violation_id, sqlite3.Binary(snapshot)))
        conn.executemany("INSERT INTO evidence VALUES (?, 'clip_frame', ?, ?)",
                         [(violation_id, i, sqlite3.Binary(frame))
                          for i, frame in enumerate(frames)])
        conn.execute("UPDATE violations SET evidence_status='complete' WHERE id=?",
                     (violation_id,))

    def list(self, conn: sqlite3.Connection, *, limit: int, offset: int = 0,
             violation_type: Optional[str] = None, since: Optional[float] = None,
             until: Optional[float] = None, plate_status: Optional[str] = None) -> list[dict]:
        clauses, params = [], []
        if violation_type:
            clauses.append("type=?"); params.append(violation_type)
        if since is not None:
            clauses.append("ts>=?"); params.append(float(since))
        if until is not None:
            clauses.append("ts<=?"); params.append(float(until))
        if plate_status:
            clauses.append("plate_status=?"); params.append(plate_status)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = conn.execute(f"SELECT * FROM violations{where} ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?",
                            (*params, int(limit), int(offset))).fetchall()
        return [self._row(row) for row in rows]

    def get(self, conn: sqlite3.Connection, violation_id: str) -> Optional[dict]:
        row = conn.execute("SELECT * FROM violations WHERE id=?", (violation_id,)).fetchone()
        return self._row(row) if row else None

    def get_evidence(self, conn: sqlite3.Connection, violation_id: str,
                     kind: str) -> Optional[list[bytes]]:
        rows = conn.execute("SELECT jpeg FROM evidence WHERE violation_id=? AND kind=? ORDER BY idx",
                            (violation_id, kind)).fetchall()
        return [bytes(row["jpeg"]) for row in rows] if rows else None

    def prune(self, conn: sqlite3.Connection, now: float, retention_days: int,
              max_evidence_bytes: int) -> None:
        conn.execute("DELETE FROM violations WHERE created_at < ?",
                     (now - max(0, retention_days) * 86400,))
        total = conn.execute("SELECT COALESCE(SUM(length(jpeg)),0) AS size FROM evidence").fetchone()["size"]
        while total > max_evidence_bytes:
            oldest = conn.execute("SELECT rowid, length(jpeg) AS size FROM evidence ORDER BY rowid LIMIT 1").fetchone()
            if oldest is None:
                break
            conn.execute("DELETE FROM evidence WHERE rowid=?", (oldest["rowid"],))
            total -= oldest["size"]

    @staticmethod
    def _row(row: sqlite3.Row) -> dict:
        data = dict(row)
        data["bbox"] = json.loads(data.pop("bbox_json"))
        data["trajectory"] = json.loads(data.pop("trajectory_json"))
        data["zone_ids"] = json.loads(data.pop("zone_ids_json"))
        data["latencies"] = json.loads(data.pop("latencies_json"))
        data["light_context"] = {"state": data.pop("light_state"),
                                 "red_elapsed_s": data.pop("red_elapsed_s")}
        return data


class SQLiteOutboxRepository:
    def enqueue(self, conn: sqlite3.Connection, kind: str, payload: dict,
                idempotency_key: str, now: float) -> int:
        cursor = conn.execute(
            """INSERT INTO telemetry_outbox
               (kind, payload_json, idempotency_key, created_at, next_attempt_at)
               VALUES (?, ?, ?, ?, ?)""",
            (kind, json.dumps(payload, ensure_ascii=False, allow_nan=False),
             str(idempotency_key), float(now), float(now)),
        )
        return int(cursor.lastrowid)

    def ready(self, conn: sqlite3.Connection, now: float, limit: int) -> list[dict]:
        rows = conn.execute("""
            SELECT item.* FROM telemetry_outbox AS item
            WHERE item.sent_at IS NULL AND item.parked=0 AND item.next_attempt_at<=?
              AND NOT EXISTS (
                  SELECT 1 FROM telemetry_outbox AS earlier
                  WHERE earlier.idempotency_key=item.idempotency_key
                    AND earlier.id < item.id AND earlier.sent_at IS NULL
                    AND earlier.parked=0
              )
            ORDER BY item.created_at, item.id LIMIT ?
        """, (float(now), int(limit))).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            result.append(item)
        return result

    def record_result(self, conn: sqlite3.Connection, item_id: int, now: float,
                      *, sent: bool, next_attempt_at: float | None = None,
                      error: str | None = None, parked: bool = False) -> None:
        conn.execute("""
            UPDATE telemetry_outbox
            SET attempts=attempts+1, next_attempt_at=COALESCE(?, next_attempt_at),
                sent_at=CASE WHEN ? THEN ? ELSE sent_at END,
                last_error=?, parked=?
            WHERE id=?
        """, (next_attempt_at, int(sent), float(now) if sent else None,
              error, int(parked), int(item_id)))

    def count(self, conn: sqlite3.Connection, unsent_only: bool = True) -> int:
        clause = " WHERE sent_at IS NULL AND parked=0" if unsent_only else ""
        return int(conn.execute(f"SELECT COUNT(*) FROM telemetry_outbox{clause}").fetchone()[0])


def init_database(path: str | os.PathLike) -> Database:
    db = Database(path)
    db.migrate()
    return db
