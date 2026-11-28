from app.detectors.base import Detector


class MotionDetector(Detector):
    def __init__(self):
        self.previous = None

    def detect(self, frame):
        if frame is None:
            return []
        try:
            import cv2
        except ImportError:
            return []

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (21, 21), 0)
        if self.previous is None:
            self.previous = gray
            return []
        delta = cv2.absdiff(self.previous, gray)
        _, threshold = cv2.threshold(delta, 25, 255, cv2.THRESH_BINARY)
        self.previous = gray
        return [{"type": "motion", "detected": cv2.countNonZero(threshold) > 500}]
