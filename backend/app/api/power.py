from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query

from app.deps import get_power_service
from app.schemas.power import SpikeRequest
from app.services.power_service import PowerService, Sample

router = APIRouter(prefix="/power", tags=["power"])


def _sample(s: Sample) -> dict:
    d = asdict(s)
    return {k: (round(v, 4) if k != "ts" else round(v, 3)) for k, v in d.items()}


@router.get("/live")
def power_live(svc: PowerService = Depends(get_power_service)):
    s = svc.latest()
    if s is None:
        raise HTTPException(503, "No power sample available yet")
    return _sample(s)


@router.get("/history")
def power_history(
    seconds: float = Query(60.0, gt=0, le=3600),
    points: int = Query(200, ge=2, le=5000),
    svc: PowerService = Depends(get_power_service),
):
    """Last `seconds` of samples, averaged into at most `points` buckets."""
    samples = svc.history(seconds, points)
    return {"seconds": seconds, "max_points": points, "n_samples": len(samples),
            "samples": [_sample(s) for s in samples]}


@router.get("/stats")
def power_stats(
    seconds: float = Query(60.0, gt=0, le=3600),
    svc: PowerService = Depends(get_power_service),
):
    return svc.stats(seconds)


@router.get("/alerts")
def power_alerts(
    limit: int = Query(20, ge=1, le=50),
    svc: PowerService = Depends(get_power_service),
):
    """Recent threshold alerts, newest first (kept in RAM, last 50)."""
    return {"alerts": [asdict(a) for a in svc.recent_alerts(limit)]}


@router.post("/sim/spike")
def power_sim_spike(req: SpikeRequest, svc: PowerService = Depends(get_power_service)):
    """Force a power_out_w spike. Only works with the simulated source."""
    inject = getattr(svc.source, "inject_spike", None)
    if inject is None:
        raise HTTPException(409, f"Source '{svc.source.name}' does not support spike injection")
    try:
        inject(req.watts, req.duration_s)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"ok": True, "watts": req.watts, "duration_s": req.duration_s}
