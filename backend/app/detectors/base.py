from abc import ABC, abstractmethod


class Detector(ABC):
    @abstractmethod
    def detect(self, frame):
        """Return detections for a frame."""
