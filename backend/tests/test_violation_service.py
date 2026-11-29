"""ViolationService: confirmed-only evaluation, bounded per-track memory, a trailing-window
stationary test, and no leftover dead state. (Red-jump / encroachment basics live in test_violations.py.)"""
import collections
from types import SimpleNamespace

import numpy as np

from app.schemas.zones import SceneConfig, Zone
from app.services.violation_service import ViolationService
from app.vision.tracker import TrackState

FRAME = np.zeros((4, 4, 3), np.uint8)


class Clock:
    def now(self):
        return 10.0


class Light:
    def __init__(self, state="red", elapsed=1.0):
        self.state, self.elapsed = state, elapsed

    def state_at(self, ts):
        return self.state

    def red_elapsed_s(self, ts):
        return self.elapsed if self.state == "red" else None


class Zones:
    def __init__(self, scene):
        self.scene = scene

    def get_scene(self, camera_id):
        return self.scene


class Vision:
    def subscribe(self, cb):
        self.cb = cb

    def unsubscribe(self, cb):
        self.cb = None


class Bus:
    def __init__(self):
        self.events = []

    def publish(self, topic, payload=None, source=""):
        self.events.append((topic, payload))


class Evidence:
    """Stub: these tests are not about evidence capture."""

    def push(self, ts, frame):
        pass

    def capture(self, violation):
        return SimpleNamespace(violation_id=violation.id, complete=True)


def scene(zebra=False):
    zs = [Zone(id="stop", kind="stop_line", points=[[0.2, 0.5], [0.8, 0.5]], approach=[0.0, 1.0], name="Stop")]
    if zebra:
        zs.append(Zone(id="zebra", kind="zebra", points=[[0.25, 0.55], [0.75, 0.55], [0.75, 0.65], [0.25, 0.65]],
                       name="Zebra"))
    zs.append(Zone(id="junction", kind="junction", points=[[0.1, 0.45], [0.9, 0.45], [0.9, 0.95], [0.1, 0.95]],
                   name="Box"))
    return SceneConfig(camera_id="cam0", frame_size=[640, 480], zones=zs)


def make(light=None, **kw):
    light = light or Light()
    svc = ViolationService(Vision(), light, Zones(scene()), Clock(), Bus(), Evidence(), **kw)
    return svc, light


def traj(points):
    """points: [(ts, (x, y)), ...] -> trajectory tuple in the tracker's (ts, (x, y), bbox) shape."""
    return tuple((float(t), (float(x), float(y)), (x - 20.0, y - 40.0, x + 20.0, float(y))) for t, (x, y) in points)


def track(track_id, trajectory, state="confirmed"):
    ts, (x, y), bbox = trajectory[-1]
    return TrackState(track_id, "car", .9, tuple(bbox), (x, y), (0.0, 0.0), state, 10, 3.0, tuple(trajectory))


def crossing(track_id, state="confirmed", x=320.0):
    """A vehicle that crosses the stop line (y=240) between t=9 and t=10."""
    return track(track_id, traj([(9.0, (x, 220.0)), (10.0, (x, 300.0))]), state)


def settled(track_id, trajectory_points, state="confirmed"):
    return track(track_id, traj(trajectory_points), state)


# --- C1: only confirmed tracks are evaluated ---------------------------------------------------

def test_tentative_and_lost_tracks_are_not_evaluated():
    svc, _ = make()
    assert svc.evaluate(10.0, [crossing(1, "tentative")]) == []
    assert svc.evaluate(10.0, [crossing(2, "lost")]) == []
    assert svc.status()["skipped_unconfirmed"] == 2
    assert svc.status()["counts"]["red_light_jump"] == 0
    got = svc.evaluate(10.0, [crossing(3, "confirmed")])
    assert [v.type for v in got] == ["red_light_jump"]


def test_a_track_that_becomes_confirmed_is_then_evaluated():
    svc, _ = make()
    assert svc.evaluate(10.0, [crossing(5, "tentative")]) == []
    assert len(svc.evaluate(10.0, [crossing(5, "confirmed")])) == 1


def test_unconfirmed_tracks_leave_no_state_behind():
    svc, _ = make()
    svc.evaluate(10.0, [crossing(1, "tentative"), crossing(2, "lost")])
    assert svc.status()["tracked_state"] == {"dedup": 0, "side_history": 0}


# --- C2: per-track memory is bounded -----------------------------------------------------------

def test_state_is_dropped_when_a_track_leaves_the_live_set():
    svc, _ = make()
    svc._on_vision(10.0, 1, FRAME, [crossing(1), crossing(2)])
    assert svc.status()["counts"]["red_light_jump"] == 2
    assert svc.status()["tracked_state"] == {"dedup": 2, "side_history": 2}
    svc._on_vision(10.1, 2, FRAME, [crossing(2)])             # track 1 was removed by the tracker
    assert svc.status()["tracked_state"] == {"dedup": 1, "side_history": 1}
    svc._on_vision(10.2, 3, FRAME, [])
    assert svc.status()["tracked_state"] == {"dedup": 0, "side_history": 0}


def test_a_live_track_is_never_reported_twice():
    svc, _ = make()
    for i in range(5):
        svc._on_vision(10.0 + i * .01, i, FRAME, [crossing(7)])
    assert svc.status()["counts"]["red_light_jump"] == 1


def test_memory_stays_flat_over_many_vehicles():
    svc, _ = make()
    peak = 0
    for i in range(1, 501):                                   # one vehicle at a time, 500 vehicles
        svc._on_vision(10.0, i, FRAME, [crossing(i)])
        state = svc.status()["tracked_state"]
        peak = max(peak, state["dedup"], state["side_history"])
    svc._on_vision(10.0, 501, FRAME, [])
    assert svc.status()["counts"]["red_light_jump"] == 500
    assert peak == 1
    assert svc.status()["tracked_state"] == {"dedup": 0, "side_history": 0}


def test_state_is_released_even_while_the_light_is_unknown():
    svc, light = make()
    svc._on_vision(10.0, 1, FRAME, [crossing(1)])
    assert svc.status()["tracked_state"]["side_history"] == 1
    light.state = "unknown"
    svc._on_vision(10.1, 2, FRAME, [])
    assert svc.status()["tracked_state"] == {"dedup": 0, "side_history": 0}


def test_prune_returns_how_many_entries_it_dropped():
    svc, _ = make()
    svc.evaluate(10.0, [crossing(1), crossing(2)])
    assert svc.prune({1, 2}) == 0
    assert svc.prune({2}) == 2                                # one dedup + one side entry for track 1
    assert svc.prune(set()) == 2


def test_latency_history_is_bounded():
    svc, _ = make()
    assert isinstance(svc._latencies, collections.deque) and svc._latencies.maxlen == 1000
    for i in range(1, 1101):
        svc.evaluate(10.0, [crossing(i)])
        svc.prune(set())
    assert len(svc._latencies) == 1000
    assert svc.status()["detection_latency_s"]["p50"] is not None


# --- C3: stationary means still for the LAST N seconds -----------------------------------------

def _encroachments(svc, trajectory_points, track_id=30):
    got = svc.evaluate(10.0, [settled(track_id, trajectory_points)])
    return [v for v in got if v.type == "stop_line_encroachment"]


def test_stopped_after_driving_counts_as_stationary():
    svc, _ = make(Light("red", 3.0), encroach_min_stop_s=2.0)
    # Drove at 100 px/s until t=7.5, then sat still for 2.5 s. The whole trajectory averages 50 px/s
    # (the old code called that "moving"); the last 2 s are completely still.
    pts = [(5.0 + 0.5 * i, (330, 300 - 100 * max(0.0, 7.5 - (5.0 + 0.5 * i)))) for i in range(6)]
    pts += [(8.0, (330, 300)), (8.5, (330, 300)), (9.0, (330, 300)), (9.5, (330, 300)), (10.0, (330, 300))]
    assert len(_encroachments(svc, pts)) == 1


def test_starting_to_move_again_is_not_stationary():
    svc, _ = make(Light("red", 3.0), encroach_min_stop_s=2.0)
    # Sat still for 4 s, then crept 20 px in the last 2 s (10 px/s). Averaged over the whole six
    # seconds that is 3 px/s (the old code: "stationary"); over the last 2 s it is moving.
    pts = [(4.0, (330, 300)), (5.0, (330, 300)), (6.0, (330, 300)), (7.0, (330, 300)), (8.0, (330, 300)),
           (9.0, (330, 310)), (10.0, (330, 320))]
    assert _encroachments(svc, pts) == []


def test_a_track_younger_than_the_window_is_never_stationary():
    svc, _ = make(Light("red", 3.0), encroach_min_stop_s=2.0)
    pts = [(9.0, (330, 300)), (9.5, (330, 300)), (10.0, (330, 300))]   # still, but only for 1 s of history
    assert _encroachments(svc, pts) == []


def test_window_edge_uses_the_sample_at_or_before_the_cutoff():
    svc, _ = make(Light("red", 3.0), encroach_min_stop_s=2.0)
    pts = [(8.0, (330, 300)), (9.0, (330, 300)), (10.0, (330, 300))]   # exactly 2 s of history
    assert len(_encroachments(svc, pts)) == 1


def test_stationary_ignores_samples_after_the_frame_time():
    svc, _ = make(encroach_min_stop_s=2.0)
    still = settled(1, [(7.0, (330, 300)), (8.0, (330, 300)), (9.0, (330, 300)), (10.0, (330, 300))])
    assert svc._stationary(still, 10.0) is True
    assert svc._stationary(still, 8.5) is False                       # at 8.5 only 1.5 s had elapsed


def test_stationary_needs_two_samples():
    svc, _ = make()
    assert svc._stationary(settled(1, [(10.0, (330, 300))]), 10.0) is False


# --- C4: cleanup -------------------------------------------------------------------------------

def test_dead_state_is_gone():
    svc, _ = make()
    assert not hasattr(svc, "_last_footprint")


def test_status_reports_the_new_fields_and_keeps_the_old_ones():
    status = make()[0].status()
    for key in ("history", "counts", "suppressed_unknown", "detection_latency_s", "detection_latency_ms",
                "skipped_unconfirmed", "tracked_state"):
        assert key in status
