import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.deps import get_light_service
from app.main import app
from app.services.clock_service import ClockService
from app.services.event_bus import EventBus
from app.services.light_service import LightService
from app.sources.base import LightObservation
from app.sources.light_sim import SimLightSource
from app.sources.light_video import VideoLightSource


class Ft:
    def __init__(self, t=960.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeCamera:
    def __init__(self, frame=None):
        self.frame = frame

    def subscribe(self, cb):
        pass

    def unsubscribe(self, cb):
        pass

    def get_latest(self):
        return None if self.frame is None else (self.frame, 1, 0.0)


def make_service(video=False, frame=None):
    ft = Ft()
    clock = ClockService(time_fn=ft, monotonic_fn=ft)
    bus = EventBus(clock)
    if video:
        src = VideoLightSource([0.3, 0.2, 0.7, 0.8])
        return LightService(src, clock, bus, camera=FakeCamera(frame), smoothing_frames=1, min_dwell_s=0.0)
    return LightService(SimLightSource(clock), clock, bus, smoothing_frames=1, min_dwell_s=0.0)


@pytest.fixture
def sim_api():
    svc = make_service()
    app.dependency_overrides[get_light_service] = lambda: svc
    try:
        yield TestClient(app), svc
    finally:
        app.dependency_overrides.pop(get_light_service, None)


def use(svc):
    app.dependency_overrides[get_light_service] = lambda: svc
    return TestClient(app)


def test_state_503_then_200_and_history(sim_api):
    client, svc = sim_api
    assert client.get("/light/state").status_code == 503
    svc.process(svc.source.observe(None, 1000.0))
    body = client.get("/light/state").json()
    assert body["state"] == "green" and body["source"] == "sim"
    h = client.get("/light/history").json()
    assert h["count"] == 1 and h["transitions"][0]["state"] == "green"
    assert client.get("/light/history", params={"limit": 200}).status_code == 200
    for bad in (0, 201, -1, "x"):
        assert client.get("/light/history", params={"limit": bad}).status_code == 422


def test_force_works_on_sim_and_validates(sim_api):
    client, svc = sim_api
    r = client.post("/light/sim/force", json={"state": "red", "duration_s": 5})
    assert r.status_code == 200 and r.json()["state"] == "red"
    svc.process(svc.source.observe(None, 1000.0))
    assert client.get("/light/state").json()["state"] == "red"
    for body in [{"state": "purple", "duration_s": 5}, {"state": "red", "duration_s": 0},
                 {"state": "red", "duration_s": -3}, {"state": "red", "duration_s": 99999},
                 {"state": "red"}, {"duration_s": 5}, {"state": 5, "duration_s": 5}, {}]:
        assert client.post("/light/sim/force", json=body).status_code == 422, body


def test_force_is_409_in_video_mode():
    try:
        client = use(make_service(video=True))
        r = client.post("/light/sim/force", json={"state": "red", "duration_s": 5})
        assert r.status_code == 409
    finally:
        app.dependency_overrides.pop(get_light_service, None)


def test_debug_jpg_503_for_sim_and_without_frame_then_200():
    try:
        assert use(make_service()).get("/light/debug.jpg").status_code == 503  # not video mode
        assert use(make_service(video=True)).get("/light/debug.jpg").status_code == 503  # no frame
        frame = np.full((240, 320, 3), 20, np.uint8)
        cv2.circle(frame, (160, 120), 40, (0, 0, 255), -1)
        svc = make_service(video=True, frame=frame)
        svc.process(LightObservation("red", 1.0, 1000.0))
        r = use(svc).get("/light/debug.jpg")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        img = cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)
        assert img is not None and img.shape == (240, 320, 3)
    finally:
        app.dependency_overrides.pop(get_light_service, None)


def test_real_wiring_light_in_lifespan():
    with TestClient(app) as client:  # the one lifespan wiring test for this step
        assert client.get("/health").status_code == 200
        import time
        end = time.time() + 3
        while time.time() < end and client.get("/light/state").status_code != 200:
            time.sleep(0.05)
        assert client.get("/light/state").json()["source"] == "sim"
        assert client.get("/light/history").json()["count"] >= 1
        assert client.get("/events", params={"topic": "light.*"}).json()["count"] >= 1
        assert get_light_service().status()["running"] is True
    assert get_light_service().status()["running"] is False
