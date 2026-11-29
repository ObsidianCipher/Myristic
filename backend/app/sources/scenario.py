"""Deterministic synthetic intersection camera and detector truth source."""
from __future__ import annotations

import math
import random
import threading
from dataclasses import dataclass
from typing import Callable, Optional

import cv2
import numpy as np

from app.sources.base import Detection


# The painted stop line (render() draws it at x=340 of 960 px). config/zones.scenario.json uses the same.
STOP_LINE_X = 340 / 960

VEHICLE_CLASSES = ("car", "motorcycle", "auto_rickshaw", "bus", "truck", "bicycle", "pedestrian")


@dataclass(frozen=True)
class ScenarioVehicle:
    id: str
    cls: str
    body_colour: tuple[int, int, int]
    rider_colour: tuple[int, int, int] = (80, 80, 80)
    plate: str = ""
    start_s: float = 0.0
    speed: float = 0.08
    waypoints: tuple[tuple[float, float], ...] = ((-0.1, 0.72), (1.1, 0.72))


@dataclass(frozen=True)
class ScenarioTruth:
    id: str
    cls: str
    bbox: tuple[float, float, float, float]
    plate: str
    colours: dict


class IntersectionScenario:
    def __init__(
        self,
        clock,
        vehicles: Optional[list[ScenarioVehicle]] = None,
        seed: int = 1,
        light_state_fn: Optional[Callable[[float], str]] = None,
        frame_size: tuple[int, int] = (960, 540),
        spawn_per_cycle: int = 8,
        red_run_fraction: float = 0.15,
        cycle_s: float = 48.0,
        loop: bool = False,
        stop_x: float = STOP_LINE_X,
    ):
        self.clock = clock
        # loop=True maps wall-clock (epoch) time onto the repeating cycle, so a live run keeps
        # producing traffic. Vehicle start_s values are then seconds into the cycle. The default
        # (False) keeps start_s as absolute seconds, which is what tests with a fake clock use.
        self.loop = bool(loop)
        self.stop_x = float(stop_x)
        self.seed = int(seed)
        self.width, self.height = frame_size
        self.light_state_fn = light_state_fn or (lambda ts: "green")
        self.red_run_fraction = float(red_run_fraction)
        self.cycle_s = float(cycle_s)
        self._plan_state_fn: Callable[[float], str] = lambda t: "unknown"
        self._spawn_per_cycle = int(spawn_per_cycle)
        self._auto = vehicles is None
        if vehicles is None:
            self.vehicles = self._generated_vehicles(spawn_per_cycle)
        else:
            normalized = []
            for vehicle in vehicles:
                if isinstance(vehicle, dict):
                    data = dict(vehicle)
                    data.setdefault("cls", data.pop("class", "car"))
                    data.setdefault("start_s", data.pop("start_time", data.get("start_s", 0.0)))
                    data.setdefault("body_colour", data.pop("body_colour", (255, 255, 255)))
                    data.setdefault("plate", data.pop("plate", ""))
                    data.setdefault("speed", data.pop("speed", 0.08))
                    data.setdefault("waypoints", tuple(map(tuple, data.pop("waypoints", ((-0.1,0.72),(1.1,0.72))))))
                    normalized.append(ScenarioVehicle(**{k:v for k,v in data.items() if k in ScenarioVehicle.__dataclass_fields__}))
                else:
                    normalized.append(vehicle)
            self.vehicles = normalized

    def align_to_light(self, plan_state_fn: Callable[[float], str], cycle_s: float) -> None:
        """Lock the traffic to the signal plan: same cycle length, and (for generated traffic)
        compliant vehicles reach the stop line on green while red runners reach it on red.
        `plan_state_fn(t)` is the signal's PLAN (e.g. SimLightSource.state_at), not the service's
        observed history, and the plan's cycle must start at t = 0 of the clock (no phase offset).
        The lamp drawn in the frame still follows `light_state_fn`."""
        self._plan_state_fn = plan_state_fn
        self.cycle_s = float(cycle_s)
        if self._auto:
            self.vehicles = self._generated_vehicles(self._spawn_per_cycle)

    def _longest_window(self, state: str, margin: float) -> Optional[tuple[float, float]]:
        """Longest stretch of the cycle (in seconds) where the light shows `state`, shrunk by margin."""
        step = 0.1
        n = int(round(self.cycle_s / step))
        best, run_start = None, None
        for i in range(n + 1):
            on = i < n and str(self._plan_state_fn(i * step)) == state
            if on and run_start is None:
                run_start = i * step
            elif not on and run_start is not None:
                run = (run_start, i * step)
                if best is None or run[1] - run[0] > best[1] - best[0]:
                    best = run
                run_start = None
        if best is None:
            return None
        lo, hi = best[0] + margin, best[1] - margin
        if hi <= lo:  # window too short for the margins: aim for its middle
            mid = (best[0] + best[1]) / 2
            return mid, mid
        return lo, hi

    def _generated_vehicles(self, count: int) -> list[ScenarioVehicle]:
        rng = random.Random(self.seed)
        classes = VEHICLE_CLASSES[:-1]
        colours = [(30, 120, 220), (180, 60, 30), (40, 180, 80), (220, 180, 40), (130, 130, 130)]
        green = self._longest_window("green", 1.0)
        red = self._longest_window("red", 1.0)
        aligned = green is not None and red is not None
        n_red = min(count, max(1, round(count * self.red_run_fraction))) if aligned and self.red_run_fraction > 0 else 0
        red_ids = set(rng.sample(range(count), n_red)) if n_red else set()
        n_green = count - n_red
        x0, x1 = -0.12, 1.12
        # Slow vehicles would still be on screen when the cycle repeats and would jump back to the
        # start, so each one must finish the whole crossing inside one cycle.
        min_speed = (x1 - x0) / self.cycle_s * 1.05
        g_i = r_i = 0
        vehicles = []
        for i in range(count):
            cls = rng.choice(classes)
            lane = 0.48 + i % 3 * 0.09
            speed = max(0.05 + rng.random() * 0.04, min_speed)
            red_runner = i in red_ids
            if aligned:
                if red_runner:
                    lo, hi = red; k, n = r_i, n_red; r_i += 1
                else:
                    lo, hi = green; k, n = g_i, n_green; g_i += 1
                cross_at = lo + (hi - lo) * (k + 0.5) / max(n, 1)   # evenly spread through the window
                start = (cross_at - (self.stop_x - x0) / speed) % self.cycle_s
            else:
                start = (i * 5.5) % self.cycle_s
            vehicles.append(ScenarioVehicle(
                id=f"V{i+1:03d}", cls=cls,
                body_colour=rng.choice(colours), rider_colour=(40, 40, 40),
                plate=f"MH{12+i:02d}AB{1000+i}", start_s=start, speed=speed,
                waypoints=((x0, lane), (x1, lane)),
            ))
        return vehicles

    def position(self, vehicle: ScenarioVehicle, ts: float) -> Optional[tuple[float, float]]:
        if self.loop:
            elapsed = (float(ts) - vehicle.start_s) % self.cycle_s
        else:
            elapsed = float(ts) - vehicle.start_s
        if elapsed < 0:
            return None
        pts = np.asarray(vehicle.waypoints, dtype=np.float64)
        if len(pts) < 2:
            return None
        total = sum(float(np.linalg.norm(pts[i + 1] - pts[i])) for i in range(len(pts) - 1))
        distance = elapsed * vehicle.speed
        if distance > total:
            return None
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            seg_len = float(np.linalg.norm(b - a))
            if distance <= seg_len:
                if seg_len == 0:
                    return None
                point = a + (b - a) * (distance / seg_len)
                return float(point[0]), float(point[1])
            distance -= seg_len
        return None

    def truth(self, ts: float) -> list[dict]:
        objects = []
        for vehicle in self.vehicles:
            pos = self.position(vehicle, ts)
            if pos is None:
                continue
            cx, cy = pos
            sizes = {
                "car": (55, 30), "motorcycle": (28, 18), "auto_rickshaw": (42, 28),
                "bus": (110, 48), "truck": (95, 48), "bicycle": (32, 20), "pedestrian": (18, 38),
            }
            bw, bh = sizes.get(vehicle.cls, (40, 30))
            px, py = cx * self.width, cy * self.height
            bbox = (px - bw / 2, py - bh / 2, px + bw / 2, py + bh / 2)
            x1, y1, x2, y2 = bbox
            if x2 < 0 or x1 > self.width or y2 < 0 or y1 > self.height:
                continue
            objects.append({"id": vehicle.id, "class": vehicle.cls, "bbox": bbox,
                            "plate": vehicle.plate,
                            "colours": {"body": vehicle.body_colour, "rider": vehicle.rider_colour}})
        return objects

    def render(self, ts: float) -> np.ndarray:
        frame = np.full((self.height, self.width, 3), (35, 35, 35), np.uint8)
        cv2.rectangle(frame, (0, 160), (self.width, 390), (75, 75, 75), -1)
        cv2.line(frame, (0, 390), (self.width, 390), (230, 230, 230), 2)
        cv2.line(frame, (250, 160), (250, 390), (30, 30, 30), 5)
        cv2.line(frame, (710, 160), (710, 390), (30, 30, 30), 5)

        # Stop line and zebra crossing.
        cv2.line(frame, (340, 205), (340, 390), (255, 255, 255), 4)
        for x in range(350, 410, 16):
            cv2.rectangle(frame, (x, 205), (x + 8, 390), (220, 220, 220), -1)

        state = str(self.light_state_fn(ts))
        lamp = {"green": (0, 220, 0), "yellow": (0, 220, 220), "red": (0, 0, 220),
                "unknown": (150, 150, 150)}.get(state, (150, 150, 150))
        cv2.rectangle(frame, (860, 50), (920, 150), (20, 20, 20), -1)
        cv2.circle(frame, (890, 100), 28, lamp, -1)

        for obj in self.truth(ts):
            x1, y1, x2, y2 = map(int, obj["bbox"])
            colour = obj["colours"]["body"]
            cv2.rectangle(frame, (x1, y1), (x2, y2), tuple(int(v) for v in colour), -1)
            cv2.putText(frame, obj["id"], (x1, max(12, y1 - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
        return frame


class ScenarioCameraSource:
    name = "scenario"
    needs_pacing = True

    def __init__(self, clock, scenario: IntersectionScenario, width: int = 960, height: int = 540):
        self.clock = clock
        self.scenario = scenario
        self.width, self.height = width, height
        self._open = False
        self._lock = threading.Lock()

    def open(self) -> bool:
        self._open = True
        return True

    def read(self) -> Optional[np.ndarray]:
        if not self._open:
            return None
        with self._lock:
            return self.scenario.render(self.clock.now())

    def close(self) -> None:
        self._open = False


class ScenarioDetector:
    name = "scenario"
    classes = VEHICLE_CLASSES

    def __init__(self, scenario: IntersectionScenario, clock, seed: int = 1,
                 jitter: float = 2.0, dropout: float = 0.1, false_positive_rate: float = 0.02):
        self.scenario = scenario
        self.clock = clock
        self.jitter = float(jitter)
        self.dropout = float(dropout)
        self.false_positive_rate = float(false_positive_rate)
        self._rng = np.random.default_rng(int(seed))

    def detect(self, frame: np.ndarray, ts: float) -> list[Detection]:
        detections = []
        for obj in self.scenario.truth(ts):
            if self._rng.random() < self.dropout:
                continue
            bbox = np.asarray(obj["bbox"], dtype=np.float64)
            bbox += self._rng.normal(0.0, self.jitter, 4)
            detections.append(Detection(bbox, obj["class"], float(self._rng.uniform(0.55, 0.99))))
        if self._rng.random() < self.false_positive_rate:
            x, y = self._rng.uniform(100, 860, 2)
            detections.append(Detection(np.array([x, y, x + 30, y + 30]), "car", 0.12))
        return detections
