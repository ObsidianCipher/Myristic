import math
import threading
import time
from typing import Callable, Optional

import numpy as np


class SimPowerSource:
    """Synthetic power telemetry, handy for eyeballing charts and alerts.

    power_in_w   slow sine, ~120 s period, 0..100 W, plus noise
    power_out_w  ~35 W baseline load with noise and occasional random spikes (+10..25 W, 2-4 s,
                 so they stay below the default 80 W limit); inject_spike() forces a bigger one
    voltage_v    ~12.0 V, sagging 0.01 V per W of load above the baseline
    current_a    power_out_w / voltage_v

    `seed` makes the noise and random spikes repeatable; `time_fn` (monotonic seconds) lets tests
    fake time, since the sine and the spike windows follow it.
    """

    name = "sim"

    BASE_LOAD_W = 35.0
    NOMINAL_V = 12.0
    SAG_V_PER_W = 0.01
    PERIOD_S = 120.0

    def __init__(self, seed: Optional[int] = None, time_fn: Callable[[], float] = time.monotonic):
        self._rng = np.random.default_rng(seed)
        self._time_fn = time_fn
        self._t0 = time_fn()
        self._lock = threading.Lock()
        self._spike_until = 0.0  # injected spike (absolute watts), in time_fn units
        self._spike_watts = 0.0
        self._rand_until = 0.0  # random spike
        self._rand_extra_w = 0.0

    def inject_spike(self, watts: float, duration_s: float) -> None:
        """Force power_out_w to `watts` (absolute, plus tiny noise) for the next `duration_s`
        seconds. A new call replaces any spike still running."""
        watts, duration_s = float(watts), float(duration_s)
        if not (math.isfinite(watts) and watts > 0):
            raise ValueError("watts must be a positive number")
        if not (math.isfinite(duration_s) and duration_s > 0):
            raise ValueError("duration_s must be a positive number")
        with self._lock:
            self._spike_watts = watts
            self._spike_until = self._time_fn() + duration_s

    def read(self) -> dict:
        now = self._time_fn()
        t = now - self._t0
        with self._lock:
            rng = self._rng
            power_in = 50.0 + 50.0 * math.sin(2 * math.pi * t / self.PERIOD_S) + rng.normal(0.0, 1.5)
            power_in = min(100.0, max(0.0, power_in))

            if now >= self._rand_until and rng.random() < 0.01:  # ~1 spike per 100 reads
                self._rand_extra_w = float(rng.uniform(10.0, 25.0))
                self._rand_until = now + float(rng.uniform(2.0, 4.0))
            extra = self._rand_extra_w if now < self._rand_until else 0.0

            if now < self._spike_until:
                power_out = self._spike_watts + rng.normal(0.0, 0.5)
            else:
                power_out = self.BASE_LOAD_W + extra + rng.normal(0.0, 1.5)
            power_out = max(0.0, power_out)

            sag = self.SAG_V_PER_W * max(0.0, power_out - self.BASE_LOAD_W)
            voltage = self.NOMINAL_V - sag + rng.normal(0.0, 0.02)

        return {
            "power_in_w": float(power_in),
            "power_out_w": float(power_out),
            "voltage_v": float(voltage),
            "current_a": float(power_out / voltage),
        }
