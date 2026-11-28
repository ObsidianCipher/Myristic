from app.detectors.motion import MotionDetector


class AnalysisService:
    def __init__(self):
        self.motion = MotionDetector()

    def analyze(self, frame):
        return {"detections": self.motion.detect(frame)}
