from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.deps import get_light_service
from app.schemas.light import ForceRequest
from app.services.light_service import LightModeError, LightService

router = APIRouter(prefix="/light", tags=["light"])


@router.get("/state")
def light_state(svc: LightService = Depends(get_light_service)):
    d = svc.state_dict()
    if d is None:
        raise HTTPException(503, "No light observation available yet")
    return d


@router.get("/history")
def light_history(
    limit: int = Query(20, ge=1, le=200),
    svc: LightService = Depends(get_light_service),
):
    """Committed state changes, newest first."""
    items = svc.history(limit)
    return {"count": len(items), "transitions": [asdict(t) for t in items]}


@router.post("/sim/force")
def light_sim_force(req: ForceRequest, svc: LightService = Depends(get_light_service)):
    """Override the simulated plan for a while. Only works with the simulated source."""
    try:
        svc.force(req.state, req.duration_s)
    except LightModeError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"ok": True, "state": req.state, "duration_s": req.duration_s}


@router.get("/debug.jpg")
def light_debug(svc: LightService = Depends(get_light_service)):
    if not svc.is_video:
        raise HTTPException(503, "Debug image is only available with LIGHT_SOURCE=video")
    jpeg = svc.debug_jpeg()
    if jpeg is None:
        raise HTTPException(503, "No frame available yet")
    return Response(content=jpeg, media_type="image/jpeg")
