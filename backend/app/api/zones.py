from __future__ import annotations

import cv2
import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Response

from app.deps import get_zone_service
from app.schemas.zones import SceneConfig
from app.services.zone_service import ZoneService

router = APIRouter(prefix="/zones", tags=["zones"])

_COLORS = {
    "stop_line": (0, 0, 255),
    "zebra": (255, 255, 255),
    "signal_roi": (0, 255, 255),
    "junction": (255, 0, 255),
}


@router.get("")
def list_scenes(svc: ZoneService = Depends(get_zone_service)):
    scenes = []
    for camera_id in sorted(svc.status()["camera_ids"]):
        scenes.append(svc.get_scene(camera_id).model_dump(mode="json"))
    return {"scenes": scenes}


@router.get("/{camera_id}")
def get_scene(camera_id: str, svc: ZoneService = Depends(get_zone_service)):
    try:
        return svc.get_scene(camera_id).model_dump(mode="json")
    except KeyError:
        raise HTTPException(404, "Camera scene not found")


@router.put("/{camera_id}")
def put_scene(camera_id: str, scene: SceneConfig, svc: ZoneService = Depends(get_zone_service)):
    if scene.camera_id != camera_id:
        raise HTTPException(422, "camera_id in body must match the path")
    try:
        scene = svc.set_scene(scene)
    except (ValueError, KeyError) as exc:
        raise HTTPException(422, str(exc))
    return scene.model_dump(mode="json")


@router.delete("/{camera_id}")
def delete_scene(camera_id: str, svc: ZoneService = Depends(get_zone_service)):
    try:
        svc.delete_scene(camera_id)
    except KeyError:
        raise HTTPException(404, "Camera scene not found")
    return {"deleted": camera_id}


@router.post("/save")
def save_zones(svc: ZoneService = Depends(get_zone_service)):
    svc.save()
    return {"saved": True, "path": str(svc.path)}


@router.get("/{camera_id}/overlay.jpg")
def zone_overlay(camera_id: str, svc: ZoneService = Depends(get_zone_service)):
    try:
        scene = svc.get_scene(camera_id)
    except KeyError:
        raise HTTPException(404, "Camera scene not found")

    camera = svc._camera
    if camera is None:
        raise HTTPException(503, "No camera frame available")
    got = camera.get_latest()
    if got is None:
        raise HTTPException(503, "No camera frame available")
    frame = got[0].copy()
    h, w = frame.shape[:2]

    for zone in scene.zones:
        pts = []
        for px, py in zone.points:
            pts.append((round(px * w), round(py * h)))
        color = _COLORS[zone.kind]
        if zone.kind == "stop_line":
            cv2.line(frame, pts[0], pts[1], color, 3)
        else:
            cv2.polylines(frame, [np.array(pts, dtype=np.int32)], True, color, 2)

    ok, buf = cv2.imencode(".jpg", frame)
    if not ok:
        raise HTTPException(503, "Could not encode overlay")
    return Response(content=buf.tobytes(), media_type="image/jpeg")
