"""Removed tracks must leave the tracker for good: no memory growth, no per-frame cost growth, and no
'resurrection' of a dead track by a new vehicle that happens to appear in the same spot."""
import threading

import numpy as np

from app.sources.base import Detection
from app.vision.tracker import ByteTracker

DT = 0.1  # 10 fps


def det(x, y=200.0, w=60.0, h=40.0, conf=0.9, cls="car"):
    return Detection(np.array([x, y, x + w, y + h]), cls, conf)


def feed(tracker, frames, start_ts, detections_for):
    """Run `frames` updates; detections_for(i) gives that frame's detections. Returns (last snapshot, next ts)."""
    snap, ts = [], start_ts
    for i in range(frames):
        snap = tracker.update(detections_for(i), ts)
        ts += DT
    return snap, ts


def test_removed_tracks_are_not_kept():
    tracker = ByteTracker(min_hits=3, max_age_s=1.0)
    ts = 0.0
    for vehicle in range(40):  # 40 vehicles, each seen for 1 s in its own lane position, then gone
        _, ts = feed(tracker, 10, ts, lambda i, v=vehicle: [det(100 + v * 7 % 400 + i * 5, 100 + v * 9 % 300)])
        _, ts = feed(tracker, 15, ts, lambda i: [])  # long enough to exceed max_age
    assert tracker.tracks == []
    assert tracker.latest_tracks() == []


def test_track_list_stays_bounded_over_a_long_run():
    tracker = ByteTracker(min_hits=3, max_age_s=1.0)
    ts, worst = 0.0, 0
    for vehicle in range(300):  # a vehicle every 2 s for 10 minutes of video
        for i in range(20):
            tracker.update([det(50 + vehicle * 13 % 500 + i * 4, 120 + vehicle * 17 % 250)] if i < 8 else [], ts)
            ts += DT
            worst = max(worst, len(tracker.tracks))
    assert worst <= 3, worst  # only the live vehicle plus any not yet aged out
    assert all(t.state != "removed" for t in tracker.tracks)


def test_new_vehicle_in_the_same_spot_gets_a_new_identity():
    tracker = ByteTracker(min_hits=3, max_age_s=1.0)
    snap, ts = feed(tracker, 8, 0.0, lambda i: [det(300, 200)])
    old = next(t for t in snap if t.state == "confirmed")
    _, ts = feed(tracker, 15, ts, lambda i: [])             # the first vehicle leaves; its track is removed
    assert tracker.latest_tracks() == []

    first = tracker.update([det(300, 200)], ts)             # a different vehicle stops exactly there
    assert len(first) == 1
    new = first[0]
    assert new.id != old.id, "a dead track was resurrected"
    assert (new.state, new.hits) == ("tentative", 1)        # it has to earn confirmation again
    assert tracker.update([det(300, 200)], ts + DT)[0].state == "tentative"
    assert tracker.update([det(300, 200)], ts + 2 * DT)[0].state == "confirmed"


def test_track_ids_are_never_reused():
    tracker = ByteTracker(min_hits=1, max_age_s=0.5)
    seen, ts = [], 0.0
    for vehicle in range(60):
        for i in range(4):
            for t in tracker.update([det(200, 200)], ts):   # always the same spot on purpose
                seen.append(t.id)
            ts += DT
        _, ts = feed(tracker, 8, ts, lambda i: [])
    assert len(seen) > 0
    ids = list(dict.fromkeys(seen))
    assert ids == sorted(ids) and len(ids) == 60


def test_a_briefly_lost_vehicle_is_still_recovered_with_its_identity():
    tracker = ByteTracker(min_hits=3, max_age_s=1.5)
    snap, ts = feed(tracker, 8, 0.0, lambda i: [det(300 + i * 4, 200)])
    original = next(t for t in snap if t.state == "confirmed").id
    snap, ts = feed(tracker, 5, ts, lambda i: [])           # 0.5 s occlusion: well inside max_age
    assert [t.state for t in snap] == ["lost"]
    snap = tracker.update([det(300 + 13 * 4, 200)], ts)
    assert [(t.id, t.state) for t in snap] == [(original, "confirmed")]


def test_update_returns_only_live_tracks_and_matches_latest_tracks():
    tracker = ByteTracker(min_hits=1, max_age_s=0.5)
    feed(tracker, 3, 0.0, lambda i: [det(100, 100), det(400, 300)])
    snap, _ = feed(tracker, 10, 0.3, lambda i: [det(100, 100)])   # the second vehicle disappears
    assert [t.state for t in snap] == ["confirmed"]
    assert [t.id for t in tracker.latest_tracks()] == [t.id for t in snap]
    assert len(tracker.tracks) == 1


def test_readers_can_poll_while_the_tracker_updates():
    tracker = ByteTracker(min_hits=1, max_age_s=0.5)
    stop, errors = threading.Event(), []

    def poll():
        while not stop.is_set():
            try:
                tracker.latest_tracks()
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

    thread = threading.Thread(target=poll)
    thread.start()
    ts = 0.0
    for vehicle in range(150):
        for i in range(8):
            tracker.update([det(50 + vehicle % 40 * 9 + i * 3, 100 + vehicle % 20 * 11)] if i < 3 else [], ts)
            ts += DT
    stop.set()
    thread.join()
    assert not errors
