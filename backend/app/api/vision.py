from dataclasses import asdict

import cv2
from fastapi import APIRouter, Depends, HTTPException, Response

from app.deps import get_vision_service
from app.services.vision_service import VisionService

router = APIRouter(prefix="/vision", tags=["vision"])


@router.get("/tracks")
def vision_tracks(svc: VisionService = Depends(get_vision_service)):
    tracks = []
    for track in svc.latest_tracks():
        d = asdict(track)
        d["trajectory"] = [list(item) for item in track.trajectory]
        tracks.append(d)
    return {"tracks": tracks}


@router.get("/status")
def vision_status(svc: VisionService = Depends(get_vision_service)):
    return svc.status()


@router.get("/debug.jpg")
def vision_debug(svc: VisionService = Depends(get_vision_service)):
    frame = svc.debug_frame()
    if frame is None:
        raise HTTPException(503, "No vision frame available")
    ok, buf = cv2.imencode(".jpg", frame)
    if not ok:
        raise HTTPException(503, "Could not encode debug frame")
    return Response(content=buf.tobytes(), media_type="image/jpeg")
