from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.deps import get_event_bus
from app.services.event_bus import EventBus, valid_pattern

router = APIRouter(prefix="/events", tags=["events"])


@router.get("")
def list_events(
    topic: Optional[str] = Query(None, max_length=100),
    limit: int = Query(50, ge=1, le=500),
    bus: EventBus = Depends(get_event_bus),
):
    """Newest first. `topic` is an exact topic, "prefix.*" or "*"."""
    if topic is not None and not valid_pattern(topic):
        raise HTTPException(422, f"invalid topic pattern '{topic}'")
    events = bus.recent(topic, limit)
    return {"count": len(events), "events": [e.to_dict() for e in events]}


@router.get("/stats")
def event_stats(bus: EventBus = Depends(get_event_bus)):
    return bus.stats()
