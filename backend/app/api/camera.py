from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse

from app.deps import get_camera_service
from app.services.camera_service import CameraService

router = APIRouter(prefix="/camera", tags=["camera"])


@router.get("/status")
def camera_status(cam: CameraService = Depends(get_camera_service)):
    return cam.status()


@router.get("/snapshot")
def camera_snapshot(cam: CameraService = Depends(get_camera_service)):
    jpeg = cam.get_jpeg()
    if jpeg is None:
        raise HTTPException(503, "No frame available yet")
    return Response(content=jpeg, media_type="image/jpeg")


@router.get("/stream")
def camera_stream(cam: CameraService = Depends(get_camera_service)):
    if cam.state == "stopped":
        raise HTTPException(503, "Camera service is not running")
    return StreamingResponse(
        cam.mjpeg_stream(),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )
