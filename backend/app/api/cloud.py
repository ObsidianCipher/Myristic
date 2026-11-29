from __future__ import annotations

import hmac
import json
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response

from app.config import settings
from app.deps import (get_cloud_store, get_clock_service, get_loopback_cloud_client,
                      get_outbox_service)
from app.db.cloud_store import CloudStore
from app.services.outbox_service import LoopbackCloudClient, OutboxService

router = APIRouter(prefix="/cloud", tags=["cloud"])
MAX_BATCH_ITEMS = 100
MAX_EVIDENCE_BYTES = 10 * 1024 * 1024


def api_key_matches(candidate: str | None, expected: str) -> bool:
    if not expected:      # no key configured: nothing matches, not even an empty header
        return False
    if candidate is None:
        candidate = ""
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def require_api_key(x_api_key: str | None = Header(default=None, alias="X-Api-Key")):
    if not settings.cloud_api_key:
        raise HTTPException(503, "Cloud API is disabled: CLOUD_API_KEY is not set")
    if not api_key_matches(x_api_key, settings.cloud_api_key):
        raise HTTPException(401, "Invalid API key")


@router.post("/ingest", dependencies=[Depends(require_api_key)])
async def cloud_ingest(request: Request, store: CloudStore = Depends(get_cloud_store),
                       clock=Depends(get_clock_service)):
    try:
        items = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(422, "Request body must be valid JSON") from exc
    if not isinstance(items, list):
        raise HTTPException(422, "Ingest body must be a list")
    if len(items) > MAX_BATCH_ITEMS:
        raise HTTPException(413, f"Batch limit is {MAX_BATCH_ITEMS} items")
    results = store.ingest(items, clock.now())
    status_code = 422 if any(result["status"] >= 400 for result in results) else 200
    return Response(
        content=json.dumps({"results": results}, ensure_ascii=False),
        status_code=status_code,
        media_type="application/json",
    )


@router.put("/evidence/{violation_id}/snapshot",
            dependencies=[Depends(require_api_key)])
async def upload_evidence(violation_id: str, request: Request,
                          store: CloudStore = Depends(get_cloud_store),
                          clock=Depends(get_clock_service)):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "image/jpeg":
        raise HTTPException(415, "Evidence content type must be image/jpeg")
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            length = int(content_length)
        except ValueError as exc:
            raise HTTPException(400, "Invalid content length") from exc
        if length < 0:
            raise HTTPException(400, "Invalid content length")
        if length > MAX_EVIDENCE_BYTES:
            raise HTTPException(413, "Evidence exceeds size limit")
    data = await request.body()
    if len(data) > MAX_EVIDENCE_BYTES:
        raise HTTPException(413, "Evidence exceeds size limit")
    if not store.put_evidence(violation_id, "snapshot", content_type, data, clock.now()):
        raise HTTPException(404, "Cloud violation not found")
    return {"ok": True, "violation_id": violation_id}


@router.get("/violations", dependencies=[Depends(require_api_key)])
def cloud_violations(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    store: CloudStore = Depends(get_cloud_store),
):
    return {"violations": store.list_violations(limit, offset)}


@router.get("/stats", dependencies=[Depends(require_api_key)])
def cloud_stats(store: CloudStore = Depends(get_cloud_store)):
    return store.stats()


@router.post("/sim/offline", dependencies=[Depends(require_api_key)])
def set_loopback_offline(
    body: dict,
    client: LoopbackCloudClient | None = Depends(get_loopback_cloud_client),
):
    if not isinstance(body.get("offline"), bool):
        raise HTTPException(422, "offline must be a boolean")
    if client is None:
        raise HTTPException(409, "Offline simulation requires CLOUD_CLIENT=loopback")
    client.set_online(not body["offline"])
    return {"offline": body["offline"]}


@router.get("/edge/status")
def edge_status(service: OutboxService = Depends(get_outbox_service)):
    return service.status()
