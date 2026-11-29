"""The vision worker must always work on the NEWEST frame and must not hold a frame while it waits for
its next slot. Holding the oldest queued frame through the pacing sleep added about 200 ms to every
detection (a 15 fps camera into a 10 fps worker)."""
import statistics
import threading
import time

import numpy as np

from app.services.vision_service import VisionService
from app.vision.tracker import ByteTracker

FRAME = np.zeros((4, 4, 3), np.uint8)


class FakeCamera:
    def subscribe(self, callback):
        self.callback = callback

    def unsubscribe(self, callback):
        self.callback = None


class RecordingDetector:
    """Records each frame's age (seconds since it was stamped) at the moment detection starts."""

    def __init__(self, delay=0.0):
        self.delay, self.seen, self.ages, self._lock = delay, [], [], threading.Lock()

    def detect(self, frame, ts):
        with self._lock:
            self.seen.append(ts)
            self.ages.append(time.monotonic() - ts)
        if self.delay:
            time.sleep(self.delay)
        return []


def make(fps, queue_size=2, delay=0.0):
    detector = RecordingDetector(delay)
    service = VisionService(FakeCamera(), detector, ByteTracker(), clock=None, fps=fps, queue_size=queue_size)
    return service, detector


def wait_for(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def produce(service, seconds, hz):
    """Stand-in for the camera thread: stamps each frame with the time it is produced."""
    end, i = time.monotonic() + seconds, 0
    while time.monotonic() < end:
        i += 1
        service._on_frame(FRAME, i, time.monotonic())
        time.sleep(1.0 / hz)


def test_takes_the_newest_queued_frame_and_skips_the_stale_one():
    service, detector = make(fps=1000)
    service._on_frame(FRAME, 1, 1.0)
    service._on_frame(FRAME, 2, 2.0)           # both are waiting when the worker starts
    service.start()
    assert wait_for(lambda: detector.seen)
    service.stop()
    assert detector.seen == [2.0]
    status = service.status()
    assert status["frames_skipped"] == 1 and status["queue_drops"] == 0


def test_overflow_drops_and_stale_skips_are_counted_separately():
    service, detector = make(fps=1000, queue_size=2)
    for i in range(1, 6):
        service._on_frame(FRAME, i, float(i))  # 5 frames into a queue of 2: three overflow drops
    service.start()
    assert wait_for(lambda: detector.seen)
    service.stop()
    assert detector.seen == [5.0]
    status = service.status()
    assert status["queue_drops"] == 3          # a real overload signal
    assert status["frames_skipped"] == 1       # normal decimation, not an overload


def test_a_frame_is_not_held_through_the_pacing_sleep():
    service, detector = make(fps=5)            # 200 ms between slots, camera at 50 Hz
    service.start()
    produce(service, 1.6, hz=50)
    service.stop()
    assert len(detector.ages) >= 4
    assert statistics.median(detector.ages) < 0.06, detector.ages
    assert max(detector.ages) < 0.15, detector.ages


def test_pacing_still_caps_the_processing_rate():
    service, detector = make(fps=20)
    service.start()
    produce(service, 1.0, hz=100)
    service.stop()
    assert 14 <= len(detector.seen) <= 24, len(detector.seen)


def test_a_slow_detector_never_falls_further_behind():
    service, detector = make(fps=20, delay=0.15)   # slower than its own slot, like YOLO on a CPU
    service.start()
    produce(service, 1.2, hz=100)
    service.stop()
    assert len(detector.ages) >= 4
    assert statistics.median(detector.ages) < 0.03, detector.ages


def test_first_frame_and_first_frame_after_a_stall_are_not_delayed():
    service, detector = make(fps=1)                # a full second between slots
    service.start()
    service._on_frame(FRAME, 1, time.monotonic())
    assert wait_for(lambda: len(detector.seen) == 1, timeout=0.5)
    service.stop()

    service, detector = make(fps=5)
    service.start()
    service._on_frame(FRAME, 1, time.monotonic())
    assert wait_for(lambda: len(detector.seen) == 1)
    time.sleep(0.6)                                # camera stalls for longer than a slot
    service._on_frame(FRAME, 2, time.monotonic())
    assert wait_for(lambda: len(detector.seen) == 2, timeout=0.5)
    service.stop()
    assert detector.ages[-1] < 0.1


def test_stop_is_prompt_even_in_a_long_pacing_wait():
    service, detector = make(fps=0.5)              # 2 s between slots
    service.start()
    service._on_frame(FRAME, 1, time.monotonic())
    assert wait_for(lambda: detector.seen)
    started = time.monotonic()
    service.stop()
    assert time.monotonic() - started < 0.5


def test_status_reports_the_new_counter_and_keeps_the_old_ones():
    service, detector = make(fps=1000)
    status = service.status()
    for key in ("running", "fps", "frames_processed", "tracks", "queue_drops", "queue_size", "frames_skipped", "latency_ms"):
        assert key in status
