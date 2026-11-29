"""Camera service: owns the capture thread, the latest-frame buffer and reconnects.

Other services never touch the camera directly. They either:
  * subscribe(callback)      -> get every frame pushed to them (analysis), or
  * get_latest()/get_jpeg()  -> pull the newest frame on demand (snapshot, stream).

Frames are numpy arrays that are replaced, never mutated, so sharing the
reference is safe as long as consumers treat them as read-only (copy before drawing).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Iterator, List, Optional, Tuple

import cv2
import numpy as np

from app.sources.base import CameraSource

log = logging.getLogger("camera")

FrameCallback = Callable[[np.ndarray, int, float], None]  # (frame, frame_id, timestamp)


class CameraService:
    def __init__(
        self,
        source: CameraSource,
        fps: int = 15,
        jpeg_quality: int = 80,
        reconnect_delay: float = 2.0,
        max_read_failures: int = 30,
        clock: Optional[Any] = None,
    ):
        # clock: optional ClockService; None keeps the old time.time() behaviour
        self._clock = clock
        self._source = source
        self._fps = max(1, fps)
        self._jpeg_quality = jpeg_quality
        self._reconnect_delay = reconnect_delay
        self._max_read_failures = max_read_failures

        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._state = "stopped"  # stopped | connecting | running | reconnecting
        self._last_error: Optional[str] = None

        self._frame: Optional[np.ndarray] = None
        self._frame_id = 0
        self._frame_ts = 0.0
        self._jpeg: Optional[bytes] = None
        self._jpeg_id = 0

        self._fps_prev_ts = 0.0
        self._measured_fps = 0.0

        self._subscribers: List[FrameCallback] = []
        self._sub_lock = threading.Lock()

    # ------------------------------------------------------------ lifecycle
    @property
    def scenario(self):
        """The synthetic intersection behind a scenario camera, else None. The detector, the light
        service and the plate reader share it so they all see the same simulated world."""
        return getattr(self._source, "scenario", None)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._state = "connecting"
        self._thread = threading.Thread(target=self._run, name="camera-capture", daemon=True)
        self._thread.start()
        log.info("camera service started (source=%s)", self._source.name)

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None
        self._state = "stopped"
        log.info("camera service stopped")

    @property
    def state(self) -> str:
        return self._state

    # ------------------------------------------------------------ subscribers
    def subscribe(self, callback: FrameCallback) -> None:
        with self._sub_lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: FrameCallback) -> None:
        with self._sub_lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    # ------------------------------------------------------------ frame access
    def get_latest(self) -> Optional[Tuple[np.ndarray, int, float]]:
        with self._cond:
            if self._frame is None:
                return None
            return self._frame, self._frame_id, self._frame_ts

    def get_jpeg(self) -> Optional[bytes]:
        got = self._jpeg_for_latest()
        return got[1] if got else None

    def wait_for_frame(self, after_id: int, timeout: float = 1.0) -> Optional[Tuple[int, bytes]]:
        """Block until a frame newer than after_id exists; return (id, jpeg) or None on timeout."""
        with self._cond:
            self._cond.wait_for(
                lambda: self._frame_id > after_id or self._stop.is_set(), timeout
            )
            if self._frame_id <= after_id:
                return None
        return self._jpeg_for_latest()

    def mjpeg_stream(self) -> Iterator[bytes]:
        """Yields multipart/x-mixed-replace chunks (boundary=frame)."""
        last_id = 0
        while not self._stop.is_set() and self._state != "stopped":
            got = self.wait_for_frame(last_id, timeout=1.0)
            if got is None:
                continue  # timeout: loop again so a dropped client is noticed
            last_id, jpeg = got
            yield (
                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                + str(len(jpeg)).encode()
                + b"\r\n\r\n"
                + jpeg
                + b"\r\n"
            )

    def status(self) -> dict:
        with self._cond:
            frame, fid, ts = self._frame, self._frame_id, self._frame_ts
        with self._sub_lock:
            n_subs = len(self._subscribers)
        return {
            "state": self._state,
            "source": self._source.name,
            "fps": round(self._measured_fps, 1),
            "frame_id": fid,
            "resolution": (
                {"width": int(frame.shape[1]), "height": int(frame.shape[0])}
                if frame is not None else None
            ),
            "last_frame_age_s": round(self._now() - ts, 2) if ts else None,
            "last_error": self._last_error,
            "subscribers": n_subs,
        }

    # ------------------------------------------------------------ internals
    def _now(self) -> float:
        return self._clock.now() if self._clock is not None else time.time()

    def _jpeg_for_latest(self) -> Optional[Tuple[int, bytes]]:
        with self._cond:
            frame, fid = self._frame, self._frame_id
            if frame is None:
                return None
            if self._jpeg is not None and self._jpeg_id == fid:
                return fid, self._jpeg
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self._jpeg_quality])
        if not ok:
            return None
        data = buf.tobytes()
        with self._cond:
            if fid >= self._jpeg_id:  # encode once per frame, shared by all clients
                self._jpeg, self._jpeg_id = data, fid
        return fid, data

    def _publish(self, frame: np.ndarray) -> None:
        now = self._now()
        with self._cond:
            if self._fps_prev_ts:
                dt = now - self._fps_prev_ts
                if dt > 0:
                    inst = 1.0 / dt
                    self._measured_fps = (
                        inst if self._measured_fps == 0 else 0.9 * self._measured_fps + 0.1 * inst
                    )
            self._fps_prev_ts = now
            self._frame = frame
            self._frame_id += 1
            self._frame_ts = now
            fid = self._frame_id
            self._cond.notify_all()
        with self._sub_lock:
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(frame, fid, now)
            except Exception:
                log.exception("frame subscriber failed")

    def _run(self) -> None:
        paced = bool(getattr(self._source, "needs_pacing", False))
        interval = 1.0 / self._fps

        while not self._stop.is_set():
            self._state = "connecting"
            if not self._source.open():
                self._last_error = f"could not open source '{self._source.name}'"
                log.warning("%s; retrying in %.1fs", self._last_error, self._reconnect_delay)
                self._state = "reconnecting"
                self._stop.wait(self._reconnect_delay)
                continue

            self._state = "running"
            self._last_error = None
            self._fps_prev_ts = 0.0
            self._measured_fps = 0.0
            failures = 0
            next_t = time.monotonic()
            log.info("camera source opened: %s", self._source.name)

            while not self._stop.is_set():
                frame = self._source.read()
                if frame is None:
                    failures += 1
                    if failures >= self._max_read_failures:
                        self._last_error = f"{failures} consecutive read failures"
                        log.warning("%s; reconnecting", self._last_error)
                        break
                    self._stop.wait(0.05)
                    continue
                failures = 0
                self._publish(frame)
                if paced:
                    next_t += interval
                    delay = next_t - time.monotonic()
                    if delay > 0:
                        self._stop.wait(delay)
                    else:
                        next_t = time.monotonic()  # fell behind, don't try to catch up

            self._source.close()
            if not self._stop.is_set():
                self._state = "reconnecting"
                self._stop.wait(self._reconnect_delay)

        self._source.close()
        self._state = "stopped"
