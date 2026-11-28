from dataclasses import dataclass
from typing import Optional, Protocol

import numpy as np


class CameraSource(Protocol):
    """Anything that can hand out BGR frames. Swap real/sim without touching services."""

    name: str
    needs_pacing: bool  # True if read() returns instantly (files, sim) so the service must throttle

    def open(self) -> bool: ...

    def read(self) -> Optional[np.ndarray]: ...

    def close(self) -> None: ...


class SignalSource(Protocol):
    """Continuous multi-channel signal. `channels` maps channel name -> sample rate (Hz).
    read(channel, n) returns the next n float32 samples in [-1, 1]."""

    name: str
    channels: dict

    def read(self, channel: str, n: int) -> np.ndarray: ...


class PowerSource(Protocol):
    """Power telemetry. read() returns one instantaneous reading as a dict with the float keys
    power_in_w, power_out_w, voltage_v and current_a. May raise; the service logs and carries on."""

    name: str

    def read(self) -> dict: ...


LIGHT_STATES = ("red", "yellow", "green", "unknown")


@dataclass(frozen=True)
class LightObservation:
    """One reading of the lamp. `state` is exactly one of LIGHT_STATES."""

    state: str
    confidence: float
    ts: float


class LightSource(Protocol):
    """Traffic-light state source. Video sources classify frames; simulated sources do not."""

    name: str
    needs_frames: bool

    def observe(self, frame: Optional[np.ndarray], ts: float) -> LightObservation: ...


@dataclass(frozen=True)
class Detection:
    """One detector output in pixel coordinates."""

    bbox_xyxy_px: np.ndarray
    cls: str
    conf: float

    def __post_init__(self):
        bbox = np.asarray(self.bbox_xyxy_px, dtype=np.float64)
        if bbox.shape != (4,):
            raise ValueError("bbox_xyxy_px must contain 4 coordinates")
        object.__setattr__(self, "bbox_xyxy_px", bbox)


class DetectorSource(Protocol):
    name: str
    classes: tuple[str, ...]

    def detect(self, frame: np.ndarray, ts: float) -> list[Detection]: ...


@dataclass(frozen=True)
class PlayResult:
    started_ts: float
    ended_ts: float
    clip_id: Optional[str] = None


class AudioOutput(Protocol):
    """Destination for a fully synthesized in-memory audio clip."""

    name: str

    def play(self, clip) -> PlayResult: ...


class UltralyticsDetector:
    """Ultralytics YOLO backend. The package is imported lazily on construction/detect.

    Obtain Indian-road weights from a trusted Indian driving-dataset (IDD) or YOLO checkpoint;
    verify its label names and licence, map model labels to this project's canonical classes in
    DETECTOR_CLASS_MAP, test auto-rickshaw/vehicle recall, and commit only reviewed weights.
    """

    name = "ultralytics"

    def __init__(self, weights: str, class_map: dict[str, str] | None = None):
        if isinstance(class_map, str):
            import json
            try:
                class_map = json.loads(class_map)
            except json.JSONDecodeError:
                class_map = {}
        self.weights = weights
        self.class_map = dict(class_map or {})
        self.classes = tuple(sorted(set(self.class_map.values()) | {"other"}))
        self._model = None

    def _load(self):
        if self._model is None:
            try:
                from ultralytics import YOLO
            except ImportError as exc:
                raise RuntimeError("ultralytics is not installed") from exc
            self._model = YOLO(self.weights)
        return self._model

    def detect(self, frame: np.ndarray, ts: float) -> list[Detection]:
        model = self._load()
        result = model.predict(frame, verbose=False)[0]
        names = getattr(result, "names", {})
        boxes = getattr(result, "boxes", None)
        if boxes is None:
            return []
        xyxy = boxes.xyxy.detach().cpu().numpy()
        conf = boxes.conf.detach().cpu().numpy()
        cls_ids = boxes.cls.detach().cpu().numpy().astype(int)
        out = []
        for box, score, cls_id in zip(xyxy, conf, cls_ids):
            if isinstance(names, dict):
                raw = names.get(cls_id, str(cls_id))
            elif isinstance(names, (list, tuple)) and 0 <= cls_id < len(names):
                raw = names[cls_id]
            else:
                raw = str(cls_id)
            canonical = self.class_map.get(str(raw), "other")
            out.append(Detection(np.asarray(box, dtype=np.float64), canonical, float(score)))
        return out
