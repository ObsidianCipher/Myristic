from app.sources.base import CameraSource, LightSource, PowerSource, SignalSource
from app.sources.camera_opencv import OpenCVCameraSource
from app.sources.camera_sim import SimCameraSource
from app.sources.light_sim import DEFAULT_PLAN, SimLightSource
from app.sources.light_video import VideoLightSource
from app.sources.power_sim import SimPowerSource
from app.sources.signal_sim import SimSignalSource
from app.sources.scenario import ScenarioDetector


def build_camera_source(spec: str, width: int = 640, height: int = 480,
                       clock=None, light_state_fn=None) -> CameraSource:
    spec = spec.strip()
    if spec == "sim":
        return SimCameraSource(width, height)
    if spec == "scenario" or spec.startswith("scenario:"):
        from app.sources.scenario import IntersectionScenario, ScenarioCameraSource
        seed_text = spec.split(":", 1)[1] if ":" in spec else "1"
        seed = int(seed_text)
        class _Clock:
            def __init__(self, inner):
                self.inner = inner
            def now(self):
                return self.inner.now() if self.inner is not None else 0.0
        real_clock = _Clock(clock)
        scenario = IntersectionScenario(real_clock, seed=seed,
                                        light_state_fn=light_state_fn,
                                        frame_size=(max(width, 960), max(height, 540)),
                                        loop=True)
        return ScenarioCameraSource(real_clock, scenario,
                                    width=scenario.width, height=scenario.height)
    if spec == "webcam" or spec.startswith("webcam:"):
        idx = spec.split(":", 1)[1] if ":" in spec else "0"
        return OpenCVCameraSource(int(idx or 0), width, height)
    if spec.startswith("file:"):
        return OpenCVCameraSource(spec[5:], loop=True, paced=True)
    if "://" in spec:
        return OpenCVCameraSource(spec)
    raise ValueError(f"Unknown CAMERA_SOURCE '{spec}'. Use sim | webcam[:N] | file:<path> | rtsp/http URL")


def build_signal_source(spec: str) -> SignalSource:
    spec = spec.strip()
    if spec == "sim":
        return SimSignalSource()
    raise ValueError(f"Unknown SIGNAL_SOURCE '{spec}'. Only 'sim' is available in the prototype")


def build_power_source(spec: str) -> PowerSource:
    spec = spec.strip()
    if spec == "sim":
        return SimPowerSource()
    raise ValueError(f"Unknown POWER_SOURCE '{spec}'. Only 'sim' is available in the prototype")


def build_detector_source(spec: str, class_map=None, scenario=None, clock=None):
    spec = spec.strip()
    if spec == "scenario":
        if scenario is None:
            raise ValueError("scenario detector needs a scenario source")
        return ScenarioDetector(scenario, clock)
    if spec.startswith("ultralytics:"):
        from app.sources.base import UltralyticsDetector
        weights = spec.split(":", 1)[1]
        if not weights:
            raise ValueError("ultralytics:<weights path> requires a weights path")
        return UltralyticsDetector(weights, class_map)
    raise ValueError(f"Unknown DETECTOR_SOURCE '{spec}'. Use scenario | ultralytics:<weights>")


def build_light_source(
    spec: str,
    clock=None,
    plan: str = DEFAULT_PLAN,
    roi="[0, 0, 1, 1]",
    min_conf: float = 0.6,
) -> LightSource:
    spec = spec.strip()
    if spec == "sim":
        if clock is None:
            raise ValueError("LIGHT_SOURCE 'sim' needs a clock")
        return SimLightSource(clock, plan)
    if spec == "video":
        return VideoLightSource(roi, min_conf)
    raise ValueError(f"Unknown LIGHT_SOURCE '{spec}'. Use sim | video")
