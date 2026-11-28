"""Separate SQLite storage used by the prototype cloud-ingest service."""
from __future__ import annotations

import json
import sqlite3

from app.db.sqlite import connect


class CloudStore:
    def __init__(self, path: str):
        self.path = str(path)

    def connection(self) -> sqlite3.Connection:
        return connect(self.path)

    def migrate(self) -> None:
        conn = self.connection()
        try:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS cloud_items (
                    idempotency_key TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    received_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cloud_evidence (
                    violation_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    content_type TEXT NOT NULL,
                    data BLOB NOT NULL,
                    received_at REAL NOT NULL,
                    PRIMARY KEY (violation_id, kind)
                );
            """)
            conn.commit()
        finally:
            conn.close()

    def ingest(self, items: list[dict], now: float) -> list[dict]:
        conn = self.connection()
        results = []
        try:
            for item in items:
                status, error = self._validate(item)
                item_id = item.get("id") if isinstance(item, dict) else None
                key = item.get("idempotency_key") if isinstance(item, dict) else None
                if status != 200:
                    results.append({"id": item_id, "status": status, "error": error})
                    continue
                payload = item["payload"]
                existing = conn.execute(
                    "SELECT payload_json FROM cloud_items WHERE idempotency_key=?",
                    (str(key),),
                ).fetchone()
                if existing is not None:
                    payload = {**json.loads(existing["payload_json"]), **payload}
                conn.execute("""
                    INSERT INTO cloud_items(idempotency_key, kind, payload_json, received_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(idempotency_key) DO UPDATE SET
                        kind=excluded.kind, payload_json=excluded.payload_json,
                        received_at=excluded.received_at
                """, (str(key), str(item["kind"]),
                      json.dumps(payload, ensure_ascii=False, allow_nan=False),
                      float(now)))
                results.append({"id": item_id, "status": 200})
            conn.commit()
            return results
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _validate(item: dict) -> tuple[int, str | None]:
        if not isinstance(item, dict):
            return 422, "item must be an object"
        if not isinstance(item.get("idempotency_key"), str) or not item["idempotency_key"]:
            return 422, "idempotency_key is required"
        if item.get("kind") not in {"violation", "heartbeat"}:
            return 422, "kind must be violation or heartbeat"
        if not isinstance(item.get("payload"), dict):
            return 422, "payload must be an object"
        if item["kind"] == "violation" and not item["payload"].get("id"):
            return 422, "violation payload requires id"
        try:
            json.dumps(item["payload"], ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            return 422, "payload must contain JSON-safe values"
        return 200, None

    def list_items(self, limit: int, offset: int) -> list[dict]:
        conn = self.connection()
        try:
            rows = conn.execute("""
                SELECT idempotency_key, kind, payload_json, received_at
                FROM cloud_items ORDER BY received_at DESC, idempotency_key
                LIMIT ? OFFSET ?
            """, (int(limit), int(offset))).fetchall()
            return [{"idempotency_key": row["idempotency_key"], "kind": row["kind"],
                     "payload": json.loads(row["payload_json"]),
                     "received_at": row["received_at"]} for row in rows]
        finally:
            conn.close()

    def list_violations(self, limit: int, offset: int) -> list[dict]:
        conn = self.connection()
        try:
            rows = conn.execute("""
                SELECT idempotency_key, payload_json, received_at
                FROM cloud_items WHERE kind='violation'
                ORDER BY received_at DESC, idempotency_key LIMIT ? OFFSET ?
            """, (int(limit), int(offset))).fetchall()
            return [{"id": row["idempotency_key"],
                     "payload": json.loads(row["payload_json"]),
                     "received_at": row["received_at"]} for row in rows]
        finally:
            conn.close()

    def stats(self) -> dict:
        conn = self.connection()
        try:
            rows = conn.execute(
                "SELECT kind, COUNT(*) AS count FROM cloud_items GROUP BY kind"
            ).fetchall()
            counts = {row["kind"]: row["count"] for row in rows}
            total = sum(counts.values())
            evidence_bytes = conn.execute(
                "SELECT COALESCE(SUM(length(data)), 0) FROM cloud_evidence"
            ).fetchone()[0]
            return {"items": total, "by_kind": counts, "evidence_bytes": evidence_bytes}
        finally:
            conn.close()

    def put_evidence(self, violation_id: str, kind: str, content_type: str,
                     data: bytes, now: float) -> bool:
        conn = self.connection()
        try:
            row = conn.execute(
                "SELECT 1 FROM cloud_items WHERE idempotency_key=? AND kind='violation'",
                (violation_id,),
            ).fetchone()
            if row is None:
                return False
            conn.execute("""
                INSERT INTO cloud_evidence(violation_id, kind, content_type, data, received_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(violation_id, kind) DO UPDATE SET
                    content_type=excluded.content_type, data=excluded.data,
                    received_at=excluded.received_at
            """, (violation_id, kind, content_type, sqlite3.Binary(data), float(now)))
            conn.commit()
            return True
        finally:
            conn.close()

    def evidence(self, violation_id: str, kind: str) -> bytes | None:
        conn = self.connection()
        try:
            row = conn.execute(
                "SELECT data FROM cloud_evidence WHERE violation_id=? AND kind=?",
                (violation_id, kind),
            ).fetchone()
            return bytes(row["data"]) if row else None
        finally:
            conn.close()
