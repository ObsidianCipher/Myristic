import math
import time
from datetime import datetime
from typing import Optional

import cv2
import numpy as np


class SimCameraSource:
    """Synthetic feed: dark background, a bouncing box (gives motion detection
    something to find) and a live timestamp."""

    name = "sim"
    needs_pacing = True

    def __init__(self, width: int = 640, height: int = 480):
        self.width = width
        self.height = height
        self._t0 = 0.0
        self._open = False

    def open(self) -> bool:
        self._t0 = time.time()
        self._open = True
        return True

    def read(self) -> Optional[np.ndarray]:
        if not self._open:
            return None
        t = time.time() - self._t0
        w, h = self.width, self.height
        frame = np.full((h, w, 3), 30, np.uint8)
        size = max(20, min(w, h) // 6)
        x = int((w - size) * (0.5 + 0.5 * math.sin(t * 0.9)))
        y = int((h - size) * (0.5 + 0.5 * math.cos(t * 0.6)))
        cv2.rectangle(frame, (x, y), (x + size, y + size), (0, 200, 255), -1)
        cv2.putText(frame, datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                    (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(frame, "SIM CAMERA", (10, h - 12),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (120, 120, 120), 1, cv2.LINE_AA)
        return frame

    def close(self) -> None:
        self._open = False
