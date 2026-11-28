from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.deps import (
    get_evidence_store,
    get_sqlite_database,
    get_violation_repository,
    get_violation_service,
)
from app.services.evidence import EvidenceStore
from app.services.violation_service import ViolationService

router = APIRouter(prefix="/violations", tags=["violations"])


@router.get("")
def list_violations(
    limit: int = Query(50, ge=1, le=500),
    type: str = "",
    since: float | None = None,
    svc: ViolationService = Depends(get_violation_service),
    offset: int = Query(0, ge=0),
    until: float | None = None,
    plate_status: str | None = None,
    database=Depends(get_sqlite_database),
    repository=Depends(get_violation_repository),
):
    allowed = {"red_light_jump", "stop_line_encroachment", "zebra_encroachment"}
    if type and type not in allowed:
        raise HTTPException(422, "Unknown violation type")
    conn = database.connection()
    try:
        stored = repository.list(conn, limit=limit + offset, offset=0,
                                 violation_type=type or None, since=since, until=until,
                                 plate_status=plate_status)
    finally:
        conn.close()
    hot = [v.to_payload() for v in svc.recent(500, type or None, since)]
    if until is not None:
        hot = [item for item in hot if item["ts"] <= until]
    if plate_status:
        hot = [item for item in hot if item.get("plate_status", "unverified") == plate_status]
    by_id = {item["id"]: item for item in stored}
    for item in hot:
        by_id[item["id"]] = {**by_id.get(item["id"], {}), **item}
    merged = sorted(by_id.values(), key=lambda item: (item["ts"], item["id"]), reverse=True)
    return {"violations": merged[offset:offset + limit]}


@router.get("/status")
def violation_status(svc: ViolationService = Depends(get_violation_service)):
    return svc.status()


@router.get("/{violation_id}")
def get_violation(violation_id: str, svc: ViolationService = Depends(get_violation_service),
                  database=Depends(get_sqlite_database),
                  repository=Depends(get_violation_repository)):
    violation = svc.get(violation_id)
    conn = database.connection()
    try:
        row = repository.get(conn, violation_id)
    finally:
        conn.close()
    if violation is not None:
        return {**(row or {}), **violation.to_payload()}
    if row is None:
        raise HTTPException(404, "Violation not found")
    return row


@router.get("/{violation_id}/snapshot.jpg")
def violation_snapshot(violation_id: str,
                       svc: ViolationService = Depends(get_violation_service),
                       evidence_store: EvidenceStore = Depends(get_evidence_store),
                       database=Depends(get_sqlite_database),
                       repository=Depends(get_violation_repository)):
    violation = _get_violation(svc, repository, database, violation_id)
    if violation is None:
        raise HTTPException(404, "Violation not found")
    evidence = evidence_store.get(violation_id)
    if evidence is not None and evidence.snapshot_jpeg:
        return Response(content=evidence.snapshot_jpeg, media_type="image/jpeg")
    conn = database.connection()
    try:
        images = repository.get_evidence(conn, violation_id, "snapshot")
    finally:
        conn.close()
    if images:
        return Response(content=images[0], media_type="image/jpeg")
    if evidence is not None and not evidence.complete:
        raise HTTPException(503, "Evidence not captured")
    if isinstance(violation, dict) and violation.get("evidence_status") == "pending":
        raise HTTPException(503, "Evidence not captured")
    raise HTTPException(404, "Evidence evicted")


@router.get("/{violation_id}/clip.mjpeg")
def violation_clip(violation_id: str,
                  svc: ViolationService = Depends(get_violation_service),
                  evidence_store: EvidenceStore = Depends(get_evidence_store),
                  database=Depends(get_sqlite_database),
                  repository=Depends(get_violation_repository)):
    violation = _get_violation(svc, repository, database, violation_id)
    if violation is None:
        raise HTTPException(404, "Violation not found")
    evidence = evidence_store.get(violation_id)
    if evidence is not None and not evidence.complete:
        raise HTTPException(503, "Evidence clip not complete")
    if evidence is not None and evidence.complete:
        frames = evidence.clip_frames
    else:
        conn = database.connection()
        try:
            frames = repository.get_evidence(conn, violation_id, "clip_frame")
        finally:
            conn.close()
        if frames is None and isinstance(violation, dict) and violation.get("evidence_status") == "complete":
            frames = []
        elif frames is None and isinstance(violation, dict) and violation.get("evidence_status") == "pending":
            raise HTTPException(503, "Evidence clip not complete")
        elif frames is None:
            raise HTTPException(404, "Evidence evicted")
    chunks = []
    for jpeg in frames:
        chunks.append(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " +
                      str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
    return Response(content=b"".join(chunks), media_type="multipart/x-mixed-replace; boundary=frame")


def _get_violation(svc, repository, database, violation_id):
    hot = svc.get(violation_id)
    if hot is not None:
        return hot
    conn = database.connection()
    try:
        return repository.get(conn, violation_id)
    finally:
        conn.close()
