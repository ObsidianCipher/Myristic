from fastapi import APIRouter, Depends, HTTPException

from app.deps import get_clock_service
from app.schemas.system import OffsetRequest, TimezoneRequest
from app.services.clock_service import ClockService

# No prefix: /time, /time/timezone, /time/offset. (/health lives in main.py.)
router = APIRouter(tags=["system"])


@router.get("/time")
def get_time(clock: ClockService = Depends(get_clock_service)):
    return clock.snapshot()


@router.put("/time/timezone")
def set_timezone(req: TimezoneRequest, clock: ClockService = Depends(get_clock_service)):
    try:
        clock.set_timezone(req.timezone)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return clock.snapshot()


@router.put("/time/offset")
def set_offset(req: OffsetRequest, clock: ClockService = Depends(get_clock_service)):
    """Simulate clock skew (testing only). Applies to every timestamp the backend produces."""
    try:
        clock.set_offset(req.offset_s)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return clock.snapshot()
