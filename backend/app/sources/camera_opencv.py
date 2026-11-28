from typing import Optional, Union

import cv2
import numpy as np


class OpenCVCameraSource:
    """Webcam index, video file (optionally looping) or network stream URL."""

    def __init__(self, target: Union[int, str], width: Optional[int] = None,
                 height: Optional[int] = None, loop: bool = False, paced: bool = False):
        self.target = target
        self.name = f"opencv:{target}"
        self.width = width
        self.height = height
        self.loop = loop
        self.needs_pacing = paced
        self._cap = None

    def open(self) -> bool:
        self.close()
        cap = cv2.VideoCapture(self.target)
        if not cap.isOpened():
            cap.release()
            return False
        if isinstance(self.target, int):
            if self.width:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            if self.height:
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        self._cap = cap
        return True

    def read(self) -> Optional[np.ndarray]:
        if self._cap is None:
            return None
        ok, frame = self._cap.read()
        if not ok and self.loop:
            self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self._cap.read()
        return frame if ok else None

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None
