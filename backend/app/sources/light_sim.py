from __future__ import annotations

import math
import threading
from typing import List, Optional, Tuple

import numpy as np

from app.sources.base import LIGHT_STATES, LightObservation

DEFAULT_PLAN = "green:20,yellow:3,red:25"
_PLAN_STATES = ("red", "yellow", "green")


def parse_plan(plan: str) -> List[Tuple[str, float]]:
    """'green:20,yellow:3,red:25' -> [('green', 20.0), ...]. Raises ValueError on anything odd."""
    if not isinstance(plan, str) or not plan.strip():
        raise ValueError("light plan must be a non-empty string like 'green:20,yellow:3,red:25'")
    out: List[Tuple[str, float]] = []
    for part in plan.split(","):
        bits = part.strip().split(":")
        if len(bits) != 2:
            raise ValueError(f"bad light plan entry '{part.strip()}', expected state:seconds")
        state = bits[0].strip().lower()
        if state not in _PLAN_STATES:
            raise ValueError(f"unknown light state '{state}' in plan, use red | yellow | green")
        try:
            dur = float(bits[1])
        except ValueError:
            raise ValueError(f"bad duration '{bits[1].strip()}' in light plan") from None
        if not math.isfinite(dur) or dur <= 0:
            raise ValueError(f"duration for '{state}' must be a positive number, got {bits[1].strip()}")
        out.append((state, dur))
    return out


class SimLightSource:
    """Simulated signal controller: repeats a plan such as 'green:20,yellow:3,red:25'.

    The position in the cycle follows the injected clock (anything with now()), so tests are
    deterministic. `phase_offset_s` shifts the cycle. force() overrides the plan for a while.
    """

    name = "sim"
    needs_frames = False

    def __init__(self, clock, plan: str = DEFAULT_PLAN, phase_offset_s: float = 0.0):
        self._clock = clock
        self._plan = parse_plan(plan)
        self._cycle = sum(d for _, d in self._plan)
        if not math.isfinite(float(phase_offset_s)):
            raise ValueError("phase_offset_s must be finite")
        self._phase = float(phase_offset_s)
        self._lock = threading.Lock()
        self._forced: Optional[Tuple[str, float]] = None  # (state, until clock time)

    @property
    def cycle_s(self) -> float:
        return self._cycle

    def state_at(self, t: float) -> str:
        pos = (t + self._phase) % self._cycle
        acc = 0.0
        for state, dur in self._plan:
            acc += dur
            if pos < acc:
                return state
        return self._plan[-1][0]  # float rounding at the very end of the cycle

    def force(self, state: str, duration_s: float) -> None:
        if state not in LIGHT_STATES:
            raise ValueError(f"state must be one of {', '.join(LIGHT_STATES)}")
        duration_s = float(duration_s)
        if not math.isfinite(duration_s) or duration_s <= 0:
            raise ValueError("duration_s must be a positive, finite number")
        with self._lock:
            self._forced = (state, self._clock.now() + duration_s)

    def observe(self, frame: Optional[np.ndarray], ts: float) -> LightObservation:
        now = self._clock.now()
        with self._lock:
            if self._forced is not None:
                state, until = self._forced
                if now < until:
                    return LightObservation(state, 1.0, ts)
                self._forced = None
        return LightObservation(self.state_at(now), 1.0, ts)
