import threading
import time

import numpy as np
from fastapi.testclient import TestClient

from app.main import app
from app.services.camera_service import CameraService
from app.sources.camera_sim import SimCameraSource


class FlakySource:
    """Fails to open N times, then serves `frames_per_open` frames and starts returning None."""

    name = "flaky"
    needs_pacing = False

    def __init__(self, fail_opens=2, frames_per_open=5):
        self.fail_opens = fail_opens
        self.frames_per_open = frames_per_open
        self.open_calls = 0
        self._served = 0

    def open(self):
        self.open_calls += 1
        if self.open_calls <= self.fail_opens:
            return False
        self._served = 0
        return True

    def read(self):
        time.sleep(0.005)
        if self._served >= self.frames_per_open:
            return None
        self._served += 1
        return np.zeros((48, 64, 3), np.uint8)

    def close(self):
        pass


def wait_until(pred, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_sim_source_produces_jpeg_and_status():
    cam = CameraService(SimCameraSource(320, 240), fps=30)
    cam.start()
    try:
        got = cam.wait_for_frame(0, timeout=2)
        assert got is not None
        _, jpeg = got
        assert jpeg[:2] == b"\xff\xd8"
        st = cam.status()
        assert st["state"] == "running"
        assert st["resolution"] == {"width": 320, "height": 240}
    finally:
        cam.stop()
    assert cam.state == "stopped"


def test_reconnects_after_open_failures_and_read_failures():
    src = FlakySource(fail_opens=2, frames_per_open=5)
    cam = CameraService(src, fps=30, reconnect_delay=0.05, max_read_failures=3)
    cam.start()
    try:
        # 2 failed opens + 1 good open, then reads dry up -> reconnect -> another open
        assert wait_until(lambda: src.open_calls >= 4)
        assert wait_until(lambda: cam.status()["frame_id"] >= 10)
    finally:
        cam.stop()


def test_subscribers_receive_frames_and_bad_subscriber_is_isolated():
    cam = CameraService(SimCameraSource(160, 120), fps=30)
    seen = []
    lock = threading.Lock()

    def good(frame, fid, ts):
        with lock:
            seen.append(fid)

    def bad(frame, fid, ts):
        raise RuntimeError("boom")

    cam.subscribe(bad)
    cam.subscribe(good)
    cam.start()
    try:
        assert wait_until(lambda: len(seen) >= 3)
    finally:
        cam.stop()


def test_mjpeg_stream_chunks():
    cam = CameraService(SimCameraSource(160, 120), fps=30)
    cam.start()
    try:
        stream = cam.mjpeg_stream()
        chunk = next(stream)
        assert chunk.startswith(b"--frame\r\nContent-Type: image/jpeg")
    finally:
        cam.stop()


def test_api_endpoints():
    with TestClient(app) as client:
        assert client.get("/health").json() == {"ok": True}
        assert wait_until(lambda: client.get("/camera/status").json()["frame_id"] > 0)
        snap = client.get("/camera/snapshot")
        assert snap.status_code == 200
        assert snap.headers["content-type"] == "image/jpeg"
        assert snap.content[:2] == b"\xff\xd8"
