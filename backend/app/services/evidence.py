"""RAM-only evidence frames and asynchronous post-roll capture for violations."""
from __future__ import annotations

import collections
import logging
import threading
import time
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

log = logging.getLogger("evidence")


@dataclass
class Evidence:
    violation_id: str
    snapshot_jpeg: Optional[bytes]
    clip_frames: list[bytes]
    complete: bool = False


class EvidenceBuffer:
    def __init__(self, buffer_s: float = 8.0, pre_s: float = 2.0, post_s: float = 2.0,
                 max_bytes: int = 64 * 1024 * 1024, max_violations: int = 50,
                 max_mb: Optional[float] = None):
        self.buffer_s = float(buffer_s)
        self.pre_s = float(pre_s)
        self.post_s = float(post_s)
        if max_mb is not None:
            max_bytes = int(max_mb * 1024 * 1024)
        self.max_bytes = max(1, int(max_bytes))
        self._ring = collections.deque()
        self._bytes = 0
        self._lock = threading.Lock()
        self.store = EvidenceStore(max_violations)

    def push(self, frame_ts: float, frame: np.ndarray) -> None:
        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            return
        jpeg = encoded.tobytes()
        with self._lock:
            self._ring.append((float(frame_ts), jpeg, frame.copy()))
            self._bytes += len(jpeg)
            cutoff = float(frame_ts) - self.buffer_s
            while self._ring and (self._ring[0][0] < cutoff or self._bytes > self.max_bytes):
                _, old, _ = self._ring.popleft()
                self._bytes -= len(old)

    feed = push

    def frames_between(self, t0: float, t1: float) -> list:
        """(timestamp, frame) pairs with t0 <= timestamp <= t1, oldest first. The arrays are the
        buffer's own copies: read them, do not draw on them."""
        with self._lock:
            return [(t, frame) for t, _, frame in self._ring if t0 <= t <= t1]

    def capture(self, violation) -> Evidence:
        violation_id = violation.id
        ts = float(violation.ts)
        with self._lock:
            frames = [(t, jpeg, frame) for t, jpeg, frame in self._ring if ts-self.pre_s <= t <= ts+self.post_s]
        if not frames:
            snapshot = self._annotated_snapshot(violation)
            ok, encoded = cv2.imencode(".jpg", snapshot, [cv2.IMWRITE_JPEG_QUALITY, 90])
            snapshot = encoded.tobytes() if ok else b""
            clip = []
        else:
            before = [item for item in frames if item[0] <= ts]
            centre = before[-1] if before else frames[-1]
            snapshot = centre[2]
            if hasattr(violation, "bbox"):
                snapshot = self._annotate(snapshot, violation)
            _, encoded = cv2.imencode(".jpg", snapshot, [cv2.IMWRITE_JPEG_QUALITY, 90])
            snapshot = encoded.tobytes()
            clip = [item[1] for item in frames]
        evidence = Evidence(violation_id, snapshot, clip, complete=False)
        self.store.put(evidence)

        def finish():
            deadline = ts + self.post_s
            deadline_wall = time.monotonic() + max(0.05, self.post_s)
            while time.monotonic() < deadline_wall:
                with self._lock:
                    future = [jpeg for t, jpeg, _ in self._ring if t <= deadline]
                    has_future = any(t >= deadline for t, _, _ in self._ring)
                if has_future:
                    evidence.clip_frames = future
                    evidence.complete = True
                    return
                time.sleep(0.02)
            with self._lock:
                evidence.clip_frames = [jpeg for t, jpeg, _ in self._ring
                                        if ts-self.pre_s <= t <= deadline]
            evidence.complete = True

        thread = threading.Thread(target=finish, name="evidence-postroll", daemon=True)
        thread.start()
        return evidence

    def _annotated_snapshot(self, violation):
        frame = np.zeros((540, 960, 3), dtype=np.uint8)
        if hasattr(violation, "bbox"):
            frame = self._annotate(frame, violation)
        return frame

    def _annotate(self, frame: np.ndarray, violation) -> np.ndarray:
        out = frame.copy()
        x1, y1, x2, y2 = map(int, violation.bbox)
        cv2.rectangle(out, (x1, y1), (x2, y2), (0, 0, 255), 3)
        light = violation.light_context.get("state", "unknown")
        cv2.putText(out, f"{light} {float(violation.ts):.3f}s", (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)
        return out

    def latest(self, violation_id: str) -> Optional[Evidence]:
        return self.store.get(violation_id)


class EvidenceStore:
    def __init__(self, max_items: int = 50):
        self.max_items = max(1, int(max_items))
        self._items = collections.OrderedDict()

    def put(self, evidence: Evidence) -> None:
        self._items[evidence.violation_id] = evidence
        self._items.move_to_end(evidence.violation_id)
        while len(self._items) > self.max_items:
            self._items.popitem(last=False)

    def get(self, violation_id: str) -> Optional[Evidence]:
        return self._items.get(violation_id)

    def status(self) -> dict:
        return {"count": len(self._items), "capacity": self.max_items}
