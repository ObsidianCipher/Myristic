import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import (announce, audio, camera, cloud, detections, enrichment, events, light, power,
                     redlist, system, violations, vision, waveform, ws, zones)
from app.config import settings
from app.deps import (
    get_camera_service,
    get_clock_service,
    get_db_logger,
    get_announcement_service,
    get_enrichment_service,
    get_outbox_writer,
    get_outbox_service,
    get_heartbeat_service,
    get_event_bus,
    get_light_service,
    get_power_service,
    get_waveform_service,
    get_vision_service,
    get_violation_service,
    get_ws_hub,
    get_zone_service,
)
from app.services.event_bus import bridge_power_alerts

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # clock first (others stamp data with it), then the bus (before every publisher). Stopped in
    # reverse, so the bus outlives the services that publish to it and the clock outlives both.
    bus, power = get_event_bus(), get_power_service()
    services = [
        get_clock_service(), bus, get_camera_service(), get_waveform_service(), power,
        get_light_service(), get_vision_service(), get_violation_service(),
        *([get_enrichment_service()] if settings.enrich_enabled else []),
        get_db_logger(),
        get_announcement_service(),
        get_outbox_writer(), get_outbox_service(), get_heartbeat_service(),
        get_ws_hub(),
    ]
    for s in services:
        s.start()
    power_bridge = bridge_power_alerts(power, bus)
    yield
    power.unsubscribe_alerts(power_bridge)
    await get_ws_hub().stop()
    for s in reversed(services):
        if s is get_ws_hub():
            continue
        s.stop()


app = FastAPI(title="Monitoring Backend (prototype)", lifespan=lifespan)
app.include_router(camera.router)
app.include_router(detections.router)
app.include_router(redlist.router)
app.include_router(waveform.router)
app.include_router(audio.router)
app.include_router(system.router)
app.include_router(power.router)
app.include_router(events.router)
app.include_router(light.router)
app.include_router(ws.router)
app.include_router(zones.router)
app.include_router(vision.router)
app.include_router(violations.router)
app.include_router(enrichment.router)
app.include_router(announce.router)
app.include_router(cloud.router)


@app.get("/health", tags=["system"])
def health():
    return {"ok": True}
