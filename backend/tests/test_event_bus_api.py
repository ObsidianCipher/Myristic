import pytest
from fastapi.testclient import TestClient

from app.deps import get_event_bus
from app.main import app
from app.services.clock_service import ClockService
from app.services.event_bus import EventBus


class FakeTime:
    def __init__(self, t=1_700_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def api():
    """Fresh unstarted bus injected into the real app. No lifespan, so no threads run."""
    ft = FakeTime()
    bus = EventBus(ClockService(time_fn=ft, monotonic_fn=ft), history_size=600)
    app.dependency_overrides[get_event_bus] = lambda: bus
    try:
        yield TestClient(app), bus
    finally:
        app.dependency_overrides.pop(get_event_bus, None)


def test_get_events_newest_first_and_filters(api):
    client, bus = api
    bus.publish("violation.detected", {"n": 1}, source="engine")
    bus.publish("light.state_changed", {"n": 2})
    bus.publish("violation.enriched", {"n": 3})
    body = client.get("/events").json()
    assert body["count"] == 3 and [e["payload"]["n"] for e in body["events"]] == [3, 2, 1]
    assert set(body["events"][0]) == {"id", "topic", "ts", "source", "payload"}
    assert [e["payload"]["n"] for e in client.get("/events", params={"topic": "violation.*"}).json()["events"]] == [3, 1]
    assert client.get("/events", params={"topic": "light.state_changed"}).json()["count"] == 1
    assert client.get("/events", params={"topic": "*"}).json()["count"] == 3
    assert client.get("/events", params={"topic": "nothing.here"}).json() == {"count": 0, "events": []}


def test_limit_bounds(api):
    client, bus = api
    for i in range(10):
        bus.publish("a.b", {"i": i})
    assert client.get("/events", params={"limit": 3}).json()["count"] == 3
    assert client.get("/events", params={"limit": 500}).status_code == 200
    for bad in (0, -1, 501, "abc"):
        assert client.get("/events", params={"limit": bad}).status_code == 422


@pytest.mark.parametrize("topic", ["a.*.b", "a b", "", "a..b", "*.x", "x" * 101])
def test_invalid_topic_pattern_is_422(api, topic):
    client, _ = api
    assert client.get("/events", params={"topic": topic}).status_code == 422


def test_stats_endpoint(api):
    client, bus = api
    bus.publish("a.b")
    bus.publish("a.b")
    body = client.get("/events/stats").json()
    assert body["published"] == 2 and body["topics"] == {"a.b": 2} and body["subscribers"] == []


def test_real_wiring_bridges_power_alerts_through_lifespan():
    with TestClient(app) as client:  # the one lifespan wiring test for this step
        assert client.get("/events/stats").json()["running"] is True
        assert get_event_bus().stats()["running"] is True
        assert client.get("/time").json()["timezone"] == "Asia/Kolkata"
    assert get_event_bus().stats()["running"] is False
