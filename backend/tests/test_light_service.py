import threading
import time

import numpy as np

from app.events import LIGHT_STATE_CHANGED
from app.services.clock_service import ClockService
from app.services.event_bus import EventBus
from app.services.light_service import LightModeError, LightService
from app.sources.base import LightObservation
from app.sources.light_sim import SimLightSource


class Ft:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeCamera:
    def __init__(self):
        self.cbs = []
        self.frame = None

    def subscribe(self, cb):
        self.cbs.append(cb)

    def unsubscribe(self, cb):
        if cb in self.cbs:
            self.cbs.remove(cb)

    def get_latest(self):
        return None if self.frame is None else (self.frame, 1, 0.0)


class FrameSource:
    name = "video"
    needs_frames = True

    def __init__(self, delay_evt=None):
        self.delay_evt, self.calls = delay_evt, 0

    def observe(self, frame, ts):
        self.calls += 1
        if self.delay_evt is not None:
            self.delay_evt.wait(5)
        return LightObservation("red", 1.0, ts)


def make(frames=1, dwell=0.0, **kw):
    ft = Ft()
    clock = ClockService(time_fn=ft, monotonic_fn=ft)
    bus = EventBus(clock)
    svc = LightService(SimLightSource(clock), clock, bus, smoothing_frames=frames,
                       min_dwell_s=dwell, **kw)
    return svc, bus, ft


def obs(state, ts, conf=1.0):
    return LightObservation(state, conf, ts)


def wait_until(pred, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.005)
    return False


# ---------------------------------------------------------------- smoothing
def test_single_wrong_frame_does_not_flip_state():
    svc, bus, _ = make(frames=5, dwell=0.5)
    t = 0.0
    for _ in range(12):  # steady green at 5 fps
        svc.process(obs("green", t)); t += 0.2
    assert svc.latest().state == "green"
    svc.process(obs("red", t)); t += 0.2  # one noisy frame
    for _ in range(6):
        svc.process(obs("green", t)); t += 0.2
    assert svc.latest().state == "green"
    assert [tr.state for tr in reversed(svc.history())] == ["green"]  # never went red


def test_sustained_change_commits_after_dwell_and_is_backdated():
    svc, _, _ = make(frames=5, dwell=0.5)
    t = 0.0
    for _ in range(10):
        svc.process(obs("green", t)); t += 0.2
    change_at = t
    seen = None
    for _ in range(15):
        tr = svc.process(obs("red", t))
        if tr:
            seen = (tr, t)
            break
        t += 0.2
    tr, committed_at = seen
    assert tr.state == "red" and tr.prev == "green"
    assert committed_at - change_at >= 0.5  # the dwell was honoured
    assert tr.ts == change_at  # stamped with the first frame of the red run
    assert svc.latest().state == "red"


def test_unknown_must_persist_and_is_never_reported_as_last_colour():
    svc, _, _ = make(frames=3, dwell=0.5)  # unknown dwell defaults to 1.0 s
    t = 0.0
    for _ in range(10):
        svc.process(obs("red", t)); t += 0.2
    svc.process(obs("unknown", t)); t += 0.2  # a short glare blip
    svc.process(obs("red", t)); t += 0.2
    svc.process(obs("red", t)); t += 0.2
    assert svc.latest().state == "red"
    for _ in range(4):  # sustained loss of the lamp, but shorter than the unknown dwell
        svc.process(obs("unknown", t)); t += 0.2
    assert svc.latest().state == "red"
    for _ in range(6):
        svc.process(obs("unknown", t)); t += 0.2
    assert svc.latest().state == "unknown"  # adopted, and reported as unknown
    assert svc.history(1)[0].state == "unknown" and svc.history(1)[0].prev == "red"
    assert svc.state_at(t) == "unknown"
    svc.process(obs("red", t)); t += 0.2
    for _ in range(6):
        svc.process(obs("red", t)); t += 0.2
    assert svc.latest().state == "red"


# ---------------------------------------------------------------- transitions / bus
def test_each_transition_is_published_once():
    svc, bus, _ = make()
    got = []
    svc.subscribe(got.append)
    for ts, s in [(1, "green"), (2, "green"), (3, "red"), (4, "red"), (5, "yellow")]:
        svc.process(obs(s, ts))
    events = bus.recent(LIGHT_STATE_CHANGED, 50)
    assert [e.payload["state"] for e in reversed(events)] == ["green", "red", "yellow"]
    assert [e.payload["previous"] for e in reversed(events)] == ["unknown", "green", "red"]
    assert bus.stats()["topics"][LIGHT_STATE_CHANGED] == 3
    assert events[0].payload["light_id"] == "main" and events[0].source == "light"
    assert [t.state for t in got] == ["green", "red", "yellow"]


def test_raising_subscriber_does_not_break_service():
    svc, _, _ = make()
    svc.subscribe(lambda tr: (_ for _ in ()).throw(RuntimeError("boom")))
    ok = []
    svc.subscribe(ok.append)
    svc.process(obs("green", 1))
    assert len(ok) == 1 and svc.latest().state == "green"


def hand_built():
    svc, _, ft = make()
    for ts, s in [(100, "green"), (130, "yellow"), (133, "red"), (158, "green"), (178, "red")]:
        svc.process(obs(s, ts))
    return svc, ft


def test_state_at():
    svc, _ = hand_built()
    assert svc.state_at(50) == "unknown"  # before the first transition
    assert svc.state_at(99.999) == "unknown"
    assert svc.state_at(100) == "green"  # exactly at a transition: the new state
    assert svc.state_at(129.9) == "green"
    assert svc.state_at(130) == "yellow"
    assert svc.state_at(133) == "red" and svc.state_at(157.9) == "red"
    assert svc.state_at(170) == "green"
    assert svc.state_at(10_000) == "red"  # after the last transition: the current state


def test_red_elapsed_s():
    svc, _ = hand_built()
    assert svc.red_elapsed_s(50) is None  # before history
    assert svc.red_elapsed_s(110) is None  # green
    assert svc.red_elapsed_s(131) is None  # yellow
    assert svc.red_elapsed_s(133) == 0.0  # exactly when red began
    assert abs(svc.red_elapsed_s(140.5) - 7.5) < 1e-9
    assert svc.red_elapsed_s(158) is None  # green again at exactly 158
    assert abs(svc.red_elapsed_s(180) - 2.0) < 1e-9  # second red phase


def test_history_ring_and_queries():
    svc, _, ft = make(history_size=3)
    for i, s in enumerate(["green", "yellow", "red", "green", "yellow"]):
        svc.process(obs(s, 100 + i * 10))
    h = svc.history(10)
    assert [t.state for t in h] == ["yellow", "green", "red"]  # newest first, capped at 3
    assert len(svc.history(2)) == 2
    assert svc.state_at(105) == "unknown"  # predates the ring
    ft.t = 150.0
    assert svc.seconds_in_state() == 10.0  # latest change began at t=140
    assert svc.status()["transitions"] == 3 and svc.status()["source"] == "sim"


def test_confidence_in_transition_and_latest():
    svc, _, _ = make()
    tr = svc.process(obs("red", 1, 0.8))
    assert tr.confidence == 0.8 and abs(svc.latest().confidence - 0.8) < 1e-9


# ---------------------------------------------------------------- sim thread / force
def test_sim_service_follows_plan_and_force_via_service():
    svc, bus, ft = make()
    ft.t = 960.0  # a multiple of the 48 s cycle: start of green
    svc.process(svc.source.observe(None, ft.t))
    assert svc.latest().state == "green"
    svc.force("red", 5)
    svc.process(svc.source.observe(None, ft.t))
    assert svc.latest().state == "red"
    ft.t += 6
    svc.process(svc.source.observe(None, ft.t))
    assert svc.latest().state == "green"


def test_force_on_video_source_raises_mode_error():
    ft = Ft()
    clock = ClockService(time_fn=ft, monotonic_fn=ft)
    svc = LightService(FrameSource(), clock, EventBus(clock), camera=FakeCamera())
    try:
        svc.force("red", 5)
    except LightModeError:
        return
    raise AssertionError("expected LightModeError")


def test_sim_thread_starts_and_stops():
    svc, _, _ = make(poll_interval_s=0.01)
    svc.start()
    assert wait_until(lambda: svc.latest() is not None)
    svc.stop()
    assert svc.status()["running"] is False
    svc.start()
    svc.stop()


# ---------------------------------------------------------------- video worker
def test_slow_classifier_never_blocks_camera_callback():
    gate = threading.Event()
    ft = Ft()
    clock = ClockService(time_fn=ft, monotonic_fn=ft)
    cam, src = FakeCamera(), FrameSource(gate)
    svc = LightService(src, clock, EventBus(clock), camera=cam, smoothing_frames=1, min_dwell_s=0.0)
    svc.start()
    assert cam.cbs == [svc._on_frame]
    frame = np.zeros((48, 64, 3), np.uint8)
    cam.cbs[0](frame, 1, 1000.0)
    assert wait_until(lambda: src.calls == 1)  # worker is now stuck inside observe()
    worst = 0.0
    for i in range(200):
        t0 = time.perf_counter()
        cam.cbs[0](frame, i + 2, 1000.0 + i)
        worst = max(worst, time.perf_counter() - t0)
    assert worst < 0.010
    assert svc.status()["frames_dropped"] >= 190  # size-1 slot, drop-oldest
    gate.set()
    assert wait_until(lambda: svc.latest() is not None and svc.latest().state == "red")
    svc.stop()
    assert cam.cbs == []  # unsubscribed
    assert svc.status()["running"] is False


def test_video_service_requires_camera():
    ft = Ft()
    clock = ClockService(time_fn=ft, monotonic_fn=ft)
    try:
        LightService(FrameSource(), clock, EventBus(clock))
    except ValueError:
        return
    raise AssertionError("expected ValueError")
