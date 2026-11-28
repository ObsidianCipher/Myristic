import threading
import time

import numpy as np

from app.events import ALL_TOPICS, SYSTEM_POWER_ALERT
from app.services.camera_service import CameraService
from app.services.event_bus import EventBus, topic_matches, valid_pattern


class FakeClock:
    def __init__(self, t=1_700_000_000.0):
        self.t = t

    def now(self):
        return self.t

    def epoch_ms(self):
        return int(self.t * 1000)


def wait_until(pred, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.002)
    return False


def make(**kw):
    bus = EventBus(FakeClock(), **kw)
    bus.start()
    return bus


def test_matching_rules():
    assert topic_matches("a.b", "a.b") and not topic_matches("a.b", "a.bc")
    assert topic_matches("a.*", "a.b") and topic_matches("a.*", "a.b.c")
    assert not topic_matches("a.*", "ab.c") and not topic_matches("a.*", "a")
    assert topic_matches("*", "anything")
    assert valid_pattern("*") and valid_pattern("violation.*") and valid_pattern("a.b")
    assert not valid_pattern("") and not valid_pattern("a.*.b") and not valid_pattern("a b")


def test_exact_prefix_star_delivery_and_order():
    bus = make()
    got = {"exact": [], "prefix": [], "all": []}
    bus.subscribe("violation.detected", lambda e: got["exact"].append(e.payload["n"]))
    bus.subscribe("violation.*", lambda e: got["prefix"].append(e.payload["n"]))
    bus.subscribe("*", lambda e: got["all"].append(e.payload["n"]))
    for n in range(50):
        bus.publish("violation.detected" if n % 2 == 0 else "violation.enriched", {"n": n})
    bus.publish("light.state_changed", {"n": 99})
    assert wait_until(lambda: len(got["all"]) == 51)
    assert wait_until(lambda: len(got["prefix"]) == 50)
    assert got["exact"] == list(range(0, 50, 2))
    assert got["prefix"] == list(range(50))
    assert got["all"] == list(range(50)) + [99]
    bus.stop()


def test_unsubscribe():
    bus = make()
    seen = []
    cb = lambda e: seen.append(e)
    bus.subscribe("*", cb)
    bus.publish("a.b")
    assert wait_until(lambda: len(seen) == 1)
    bus.unsubscribe(cb)
    bus.publish("a.b")
    time.sleep(0.05)
    assert len(seen) == 1 and bus.stats()["subscribers"] == []
    bus.stop()


def test_raising_subscriber_isolated_and_counted():
    bus = make()
    good = []

    def bad(e):
        raise RuntimeError("boom")

    bus.subscribe("*", bad, name="bad")
    bus.subscribe("*", good.append, name="good")
    for _ in range(5):
        bus.publish("x.y")
    assert wait_until(lambda: len(good) == 5)
    assert wait_until(lambda: any(s["name"] == "bad" and s["errors"] == 5
                                  for s in bus.stats()["subscribers"]))
    bus.stop()


def test_slow_subscriber_never_blocks_publisher_and_drops_oldest():
    bus = make(queue_size=50)
    gate = threading.Event()
    slow_seen = []

    def slow(e):
        slow_seen.append(e.payload["i"])
        gate.wait(5)

    bus.subscribe("*", slow, name="slow")
    t0 = time.perf_counter()
    for i in range(1000):
        bus.publish("t.x", {"i": i})
    assert time.perf_counter() - t0 < 0.5  # 1000 publishes; generous bound for CI
    st = {s["name"]: s for s in bus.stats()["subscribers"]}
    assert st["slow"]["dropped"] >= 1000 - 50 - 1
    gate.set()
    assert wait_until(lambda: len(slow_seen) >= 50)
    assert slow_seen[-1] == 999  # newest kept, oldest dropped
    assert slow_seen == sorted(slow_seen)  # order preserved
    bus.stop()


def test_fast_subscriber_receives_everything_with_big_queue():
    bus = make(queue_size=2000)
    gate = threading.Event()
    fast = []
    bus.subscribe("*", lambda e: gate.wait(5), name="slow")
    bus.subscribe("*", fast.append, name="fast")
    t0 = time.perf_counter()
    for i in range(1000):
        bus.publish("t.x", {"i": i})
    assert time.perf_counter() - t0 < 0.5
    assert wait_until(lambda: len(fast) == 1000)
    assert [e.payload["i"] for e in fast] == list(range(1000))
    gate.set()
    bus.stop()


def test_history_ring_and_recent():
    bus = make(history_size=5)
    for i in range(8):
        bus.publish("a.x" if i % 2 else "b.y", {"i": i})
    allr = bus.recent()
    assert [e.payload["i"] for e in allr] == [7, 6, 5, 4, 3]
    assert [e.payload["i"] for e in bus.recent("a.*")] == [7, 5, 3]
    assert [e.payload["i"] for e in bus.recent("b.y", limit=1)] == [6]
    bus.stop()


def test_timestamps_ids_and_stats():
    clock = FakeClock(1000.0)
    bus = EventBus(clock)
    e1 = bus.publish("a.b", {"k": 1}, source="test")
    clock.t = 1001.5
    e2 = bus.publish("a.b")
    assert (e1.ts, e2.ts, e1.source) == (1000.0, 1001.5, "test")
    assert e1.id != e2.id and e1.id < e2.id and e1.id.startswith("1000000-")
    st = bus.stats()
    assert st["published"] == 2 and st["topics"] == {"a.b": 2}


def test_publish_never_raises_even_with_broken_clock():
    class Broken:
        def now(self):
            raise RuntimeError("x")

        def epoch_ms(self):
            raise RuntimeError("x")

    ev = EventBus(Broken()).publish("a.b", {"k": 1})
    assert ev.topic == "a.b"


def test_stop_joins_threads_and_is_restartable():
    bus = make()
    seen = []
    bus.subscribe("*", seen.append)
    threads = [s.thread for s in bus._subs]
    bus.publish("a.b")
    bus.stop()
    assert not any(t.is_alive() for t in threads)
    assert len(seen) == 1  # drained on stop
    bus.start()
    bus.publish("a.b")
    assert wait_until(lambda: len(seen) == 2)
    bus.stop()


def test_topic_constants_are_unique():
    assert len(set(ALL_TOPICS)) == len(ALL_TOPICS) and SYSTEM_POWER_ALERT == "system.power_alert"


# ---- camera + injected clock ------------------------------------------------
class OneShot:
    name = "oneshot"
    needs_pacing = False

    def open(self):
        return True

    def read(self):
        return np.zeros((4, 4, 3), np.uint8)

    def close(self):
        pass


def test_camera_uses_injected_clock_and_default_unchanged():
    clock = FakeClock(5000.0)
    cam = CameraService(OneShot(), clock=clock)
    cam._publish(np.zeros((4, 4, 3), np.uint8))
    assert cam.get_latest()[2] == 5000.0
    seen = []
    cam.subscribe(lambda f, i, ts: seen.append(ts))
    clock.t = 5001.0
    cam._publish(np.zeros((4, 4, 3), np.uint8))
    assert seen == [5001.0] and cam.status()["last_frame_age_s"] == 0.0

    plain = CameraService(OneShot())
    plain._publish(np.zeros((4, 4, 3), np.uint8))
    assert abs(plain.get_latest()[2] - time.time()) < 5


# ---- power alert -> bus bridge ----------------------------------------------
from app.config import Settings  # noqa: E402
from app.services.clock_service import ClockService  # noqa: E402
from app.services.event_bus import bridge_power_alerts  # noqa: E402
from app.services.power_service import PowerService, PowerThresholds  # noqa: E402


class _Scripted:
    name = "scripted"

    def __init__(self, readings):
        self._r, self._i = list(readings), 0

    def read(self):
        r = self._r[min(self._i, len(self._r) - 1)]
        self._i += 1
        return {"power_in_w": 50.0, "power_out_w": 35.0, "voltage_v": 12.0, "current_a": 2.9, **r}


class _Ft:
    def __init__(self, t=1_700_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_power_alert_is_bridged_to_the_bus_once():
    ft = _Ft()
    clock = ClockService(time_fn=ft, monotonic_fn=ft)
    bus = EventBus(clock)
    bus.start()
    svc = PowerService(_Scripted([{}, {"power_out_w": 95.0}, {"power_out_w": 96.0}]), clock,
                       thresholds=PowerThresholds(max_power_out_w=80.0))
    cb = bridge_power_alerts(svc, bus)
    got = []
    bus.subscribe("system.*", got.append)
    for _ in range(3):
        svc.sample_once()
        ft.t += 1
    assert wait_until(lambda: len(got) == 1)
    time.sleep(0.05)
    assert len(got) == 1  # edge-triggered: the second breaching sample does not re-alert
    ev = got[0]
    assert ev.topic == SYSTEM_POWER_ALERT and ev.source == "power"
    assert ev.payload == {"ts": 1_700_000_001.0, "kind": "over_power", "value": 95.0, "limit": 80.0}
    assert ev.ts == 1_700_000_001.0  # stamped by the bus clock when the breaching sample was taken
    svc.unsubscribe_alerts(cb)
    bus.stop()


# ---- IST default ------------------------------------------------------------
def test_ist_is_the_default_timezone():
    import os

    if os.environ.get("CLOCK_TIMEZONE") is None:
        assert Settings().clock_timezone == "Asia/Kolkata"
    snap = ClockService(time_fn=_Ft(), monotonic_fn=_Ft(), timezone="Asia/Kolkata").snapshot()
    assert snap["utc_offset_minutes"] == 330
    assert snap["local_iso"].endswith("+05:30")
