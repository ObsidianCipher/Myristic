import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.deps import get_clock_service
from app.main import app
from app.services.clock_service import ClockService, seconds_to_next_boundary

# 2023-11-14 22:13:20.123 UTC
T0 = 1_700_000_000.123


class FakeTime:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


def wait_until(pred, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def make_clock(**kw):
    return ClockService(time_fn=FakeTime(), monotonic_fn=FakeTime(100.0), **kw)


# ---------------------------------------------------------------- time values
def test_fake_time_gives_deterministic_iso_and_epoch_ms():
    clock = make_clock()
    assert clock.now() == pytest.approx(T0)
    assert clock.iso() == "2023-11-14T22:13:20.123Z"
    assert clock.epoch_ms() == 1_700_000_000_123
    assert clock.now_utc().isoformat() == "2023-11-14T22:13:20.123000+00:00"


def test_now_utc_is_timezone_aware():
    clock = make_clock()
    assert clock.now_utc().utcoffset().total_seconds() == 0
    assert clock.now_local().utcoffset() is not None


@pytest.mark.parametrize("zone, local_prefix, offset_min", [
    ("Asia/Kolkata", "2023-11-15T03:43:20.123+05:30", 330),
    ("America/New_York", "2023-11-14T17:13:20.123-05:00", -300),
    ("UTC", "2023-11-14T22:13:20.123+00:00", 0),
])
def test_timezone_conversion(zone, local_prefix, offset_min):
    clock = make_clock(timezone=zone)
    assert clock.now_local().tzinfo.key == zone
    snap = clock.snapshot()
    assert snap["timezone"] == zone
    assert snap["local_iso"] == local_prefix
    assert snap["utc_offset_minutes"] == offset_min
    assert snap["utc_iso"] == "2023-11-14T22:13:20.123Z"  # UTC never changes with the zone


def test_set_timezone_switches_zone_and_invalid_zone_raises():
    clock = make_clock()
    clock.set_timezone("Asia/Kolkata")
    assert clock.snapshot()["utc_offset_minutes"] == 330
    for bad in ("Mars/Olympus", "", "   ", "../etc/passwd"):
        with pytest.raises(ValueError):
            clock.set_timezone(bad)
    assert clock.timezone == "Asia/Kolkata"  # a failed call changes nothing


def test_constructor_rejects_invalid_zone():
    with pytest.raises(ValueError):
        ClockService(timezone="Not/AZone")


def test_offset_is_applied_to_every_time_view():
    clock = make_clock()
    clock.set_offset(90.0)
    assert clock.now() == pytest.approx(T0 + 90.0)
    assert clock.iso() == "2023-11-14T22:14:50.123Z"
    assert clock.epoch_ms() == 1_700_000_090_123
    assert clock.snapshot()["offset_s"] == 90.0
    clock.set_offset(-30)
    assert clock.iso() == "2023-11-14T22:12:50.123Z"
    assert ClockService(time_fn=FakeTime(), offset_s=5.0).now() == pytest.approx(T0 + 5.0)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_offset_rejected(bad):
    clock = make_clock()
    with pytest.raises(ValueError):
        clock.set_offset(bad)
    assert clock.offset_s == 0.0


def test_monotonic_and_uptime_follow_injected_function():
    mono = FakeTime(100.0)
    clock = ClockService(time_fn=FakeTime(), monotonic_fn=mono)
    assert clock.monotonic() == 100.0
    assert clock.uptime_s() == 0.0
    mono.t = 107.5
    assert clock.uptime_s() == pytest.approx(7.5)
    assert clock.snapshot()["uptime_s"] == pytest.approx(7.5)


def test_snapshot_has_all_fields():
    snap = make_clock(timezone="Asia/Kolkata", offset_s=1.0).snapshot()
    assert set(snap) == {"utc_iso", "local_iso", "timezone", "utc_offset_minutes",
                         "epoch_ms", "uptime_s", "offset_s"}


# ---------------------------------------------------------------- tick thread
def test_seconds_to_next_boundary_is_computed_from_the_clock():
    assert seconds_to_next_boundary(10.25) == pytest.approx(0.75)
    assert seconds_to_next_boundary(10.999) == pytest.approx(0.001)
    assert seconds_to_next_boundary(10.0) == pytest.approx(1.0)  # on the boundary: wait a full second


def test_tick_delivers_snapshots_aligned_to_the_second_and_isolates_bad_subscribers():
    clock = ClockService()  # real time
    good, bad_calls = [], []
    lock = threading.Lock()

    def good_cb(snap):
        with lock:
            good.append(snap)

    def bad_cb(snap):
        bad_calls.append(snap)
        raise RuntimeError("boom")

    clock.subscribe(bad_cb)
    clock.subscribe(good_cb)
    assert clock.status()["subscribers"] == 2
    clock.start()
    try:
        assert clock.status()["running"] is True
        assert wait_until(lambda: len(good) >= 2, timeout=3.5)
    finally:
        clock.stop()

    assert len(bad_calls) >= 2  # the failing callback was called every tick...
    assert len(good) >= 2       # ...and never stopped the good one
    for snap in good[:2]:
        assert snap["epoch_ms"] % 1000 < 500  # fired just after a second boundary, not mid-second
        assert {"utc_iso", "local_iso", "timezone", "epoch_ms"} <= set(snap)
    assert good[1]["epoch_ms"] - good[0]["epoch_ms"] == pytest.approx(1000, abs=250)  # no drift
    assert clock.status()["running"] is False


def test_unsubscribe_stops_delivery_and_unknown_callback_is_ignored():
    clock = make_clock()
    cb = lambda snap: None  # noqa: E731
    clock.subscribe(cb)
    clock.unsubscribe(cb)
    clock.unsubscribe(cb)  # second time is a no-op
    assert clock.status()["subscribers"] == 0


def test_start_is_idempotent_and_stop_joins_the_thread():
    clock = ClockService()
    clock.start()
    first = clock._thread
    clock.start()
    assert clock._thread is first
    assert first.daemon
    clock.stop()
    assert not first.is_alive()
    clock.start()  # can be restarted
    assert clock.status()["running"] is True
    clock.stop()


def test_status_reports_configuration():
    clock = make_clock(timezone="Asia/Kolkata", offset_s=2.0)
    assert clock.status() == {"running": False, "timezone": "Asia/Kolkata",
                              "offset_s": 2.0, "subscribers": 0}


# ---------------------------------------------------------------- API
@pytest.fixture
def client():
    """Fake-time clock injected into the real app. No lifespan, so no background threads run."""
    clock = ClockService(time_fn=FakeTime(), monotonic_fn=FakeTime(100.0))
    app.dependency_overrides[get_clock_service] = lambda: clock
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_clock_service, None)


def test_api_get_time(client):
    r = client.get("/time")
    assert r.status_code == 200
    body = r.json()
    assert body["utc_iso"] == "2023-11-14T22:13:20.123Z"
    assert body["epoch_ms"] == 1_700_000_000_123
    assert body["timezone"] == "UTC" and body["offset_s"] == 0.0


def test_api_put_timezone(client):
    r = client.put("/time/timezone", json={"timezone": "Asia/Kolkata"})
    assert r.status_code == 200
    assert r.json()["timezone"] == "Asia/Kolkata"
    assert r.json()["utc_offset_minutes"] == 330
    assert client.get("/time").json()["timezone"] == "Asia/Kolkata"  # it stuck


@pytest.mark.parametrize("body", [
    {"timezone": "Mars/Olympus"},
    {"timezone": "   "},
    {"timezone": ""},
    {"timezone": 5},
    {},
    {"tz": "UTC"},
])
def test_api_put_timezone_rejects_bad_input_with_422(client, body):
    assert client.put("/time/timezone", json=body).status_code == 422
    assert client.get("/time").json()["timezone"] == "UTC"


def test_api_put_offset(client):
    r = client.put("/time/offset", json={"offset_s": 120.5})
    assert r.status_code == 200
    assert r.json()["offset_s"] == 120.5
    assert r.json()["epoch_ms"] == 1_700_000_120_623
    assert client.put("/time/offset", json={"offset_s": -3600}).status_code == 200  # edge is allowed
    assert client.put("/time/offset", json={"offset_s": 3600}).status_code == 200


@pytest.mark.parametrize("body", [
    {"offset_s": 3600.01},
    {"offset_s": -3601},
    {"offset_s": "abc"},
    {"offset_s": None},
    {},
])
def test_api_put_offset_rejects_bad_input_with_422(client, body):
    assert client.put("/time/offset", json=body).status_code == 422
    assert client.get("/time").json()["offset_s"] == 0.0


def test_health_still_exists_and_real_wiring_serves_time():
    with TestClient(app) as c:  # real lifespan + real singleton clock
        assert c.get("/health").json() == {"ok": True}
        body = c.get("/time").json()
        assert body["timezone"] == "Asia/Kolkata"
        assert abs(body["epoch_ms"] / 1000 - time.time()) < 5
        assert get_clock_service().status()["running"] is True
    assert get_clock_service().status()["running"] is False
