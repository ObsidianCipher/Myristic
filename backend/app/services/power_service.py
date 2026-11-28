"""Power service: samples power in/out from a PowerSource on a background thread, keeps a rolling
in-memory history, derives stats (averages, trapezoidal energy, efficiency) and raises one-shot
alerts when a reading crosses a threshold.

Timestamps come from the injected ClockService, so they match every other service and tests can
fake time. Data goes out through subscribe() (every Sample) and subscribe_alerts() (every
PowerAlert), which is where a DB logger can attach later. Everything is RAM only.
"""
from __future__ import annotations

import logging
import math
import threading
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict, List, Optional

import numpy as np

from app.services.clock_service import ClockService
from app.sources.base import PowerSource

log = logging.getLogger("power")

ALERT_HISTORY = 50
_NO_POWER_W = 0.01  # average input below this counts as "about 0" when computing efficiency


@dataclass(frozen=True)
class Sample:
    ts: float  # epoch seconds from the ClockService
    power_in_w: float
    power_out_w: float
    voltage_v: float
    current_a: float
    net_w: float  # power_in_w - power_out_w


@dataclass(frozen=True)
class PowerThresholds:
    max_power_out_w: float = 80.0
    min_voltage_v: float = 11.0
    max_current_a: float = 8.0
    hysteresis: float = 0.02  # fraction of the limit a value must recover by before re-arming


@dataclass(frozen=True)
class PowerAlert:
    ts: float
    kind: str  # over_power | under_voltage | over_current
    value: float
    limit: float


SampleCallback = Callable[[Sample], None]
AlertCallback = Callable[[PowerAlert], None]


def _round(x: float, nd: int = 4) -> float:
    return round(float(x), nd)


class PowerService:
    def __init__(
        self,
        source: PowerSource,
        clock: ClockService,
        sample_interval_s: float = 1.0,
        history_size: int = 3600,
        thresholds: PowerThresholds = PowerThresholds(),
    ):
        if sample_interval_s <= 0:
            raise ValueError("sample_interval_s must be > 0")
        if history_size < 1:
            raise ValueError("history_size must be >= 1")
        self._source = source
        self._clock = clock
        self._interval = float(sample_interval_s)
        self._thresholds = thresholds

        self._history: Deque[Sample] = deque(maxlen=int(history_size))
        self._alerts: Deque[PowerAlert] = deque(maxlen=ALERT_HISTORY)
        self._breached: Dict[str, bool] = {}
        self._count = 0
        self._lock = threading.Lock()  # guards history, alerts, breach state, count

        self._subscribers: List[SampleCallback] = []
        self._alert_subscribers: List[AlertCallback] = []
        self._sub_lock = threading.Lock()

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="power-sampler", daemon=True)
        self._thread.start()
        log.info("power service started (source=%s, every %.3f s)", self._source.name, self._interval)

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None
        log.info("power service stopped")

    # ------------------------------------------------------------ subscribers
    def subscribe(self, callback: SampleCallback) -> None:
        with self._sub_lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: SampleCallback) -> None:
        with self._sub_lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    def subscribe_alerts(self, callback: AlertCallback) -> None:
        with self._sub_lock:
            self._alert_subscribers.append(callback)

    def unsubscribe_alerts(self, callback: AlertCallback) -> None:
        with self._sub_lock:
            if callback in self._alert_subscribers:
                self._alert_subscribers.remove(callback)

    # ------------------------------------------------------------ sampling
    @property
    def source(self) -> PowerSource:
        return self._source

    def sample_once(self) -> Optional[Sample]:
        """Read the source once, store the sample, evaluate thresholds and notify subscribers.
        Returns the Sample, or None if the source failed or returned something unusable. The
        background thread calls this every interval; tests can call it directly."""
        try:
            raw = self._source.read()
            p_in = float(raw["power_in_w"])
            p_out = float(raw["power_out_w"])
            volts = float(raw["voltage_v"])
            amps = float(raw["current_a"])
            if not all(math.isfinite(v) for v in (p_in, p_out, volts, amps)):
                raise ValueError(f"non-finite reading: {raw}")
        except Exception:
            log.exception("power source read failed (%s)", getattr(self._source, "name", "?"))
            return None

        sample = Sample(self._clock.now(), p_in, p_out, volts, amps, p_in - p_out)
        with self._lock:
            self._history.append(sample)
            self._count += 1
            alerts = self._evaluate(sample)
            self._alerts.extend(alerts)

        with self._sub_lock:
            subs = list(self._subscribers)
            alert_subs = list(self._alert_subscribers)
        for cb in subs:
            try:
                cb(sample)
            except Exception:
                log.exception("power subscriber failed")
        for alert in alerts:
            log.warning("power alert: %s value=%.3f limit=%.3f", alert.kind, alert.value, alert.limit)
            for cb in alert_subs:
                try:
                    cb(alert)
                except Exception:
                    log.exception("power alert subscriber failed")
        return sample

    # ------------------------------------------------------------ queries
    def latest(self) -> Optional[Sample]:
        with self._lock:
            return self._history[-1] if self._history else None

    def history(self, seconds: float = 60.0, max_points: int = 200) -> List[Sample]:
        """Samples from the last `seconds`, oldest first. With more than `max_points`, they are
        averaged into `max_points` equal-count buckets (timestamp = bucket mean)."""
        if seconds <= 0:
            raise ValueError("seconds must be > 0")
        if max_points < 1:
            raise ValueError("max_points must be >= 1")
        window = self._window(seconds)
        n = len(window)
        if n <= max_points:
            return window

        arr = np.array([[s.ts, s.power_in_w, s.power_out_w, s.voltage_v, s.current_a] for s in window])
        edges = np.linspace(0, n, max_points + 1).astype(int)  # strictly increasing since n > max_points
        sums = np.add.reduceat(arr, edges[:-1], axis=0)
        means = sums / np.diff(edges)[:, None]
        return [
            Sample(float(ts), float(pi), float(po), float(v), float(a), float(pi - po))
            for ts, pi, po, v, a in means
        ]

    def stats(self, seconds: float = 60.0) -> dict:
        """Aggregates over the last `seconds`. Energy is trapezoidal over the real timestamps;
        efficiency_pct is energy out / energy in (None when input is about zero)."""
        if seconds <= 0:
            raise ValueError("seconds must be > 0")
        window = self._window(seconds)
        n = len(window)
        if n == 0:
            return {
                "window_s": seconds, "n_samples": 0, "span_s": 0.0,
                "avg_power_in_w": None, "min_power_in_w": None, "max_power_in_w": None,
                "avg_power_out_w": None, "min_power_out_w": None, "max_power_out_w": None,
                "avg_voltage_v": None, "energy_in_wh": 0.0, "energy_out_wh": 0.0,
                "efficiency_pct": None,
            }

        ts = np.array([s.ts for s in window])
        p_in = np.array([s.power_in_w for s in window])
        p_out = np.array([s.power_out_w for s in window])
        volts = np.array([s.voltage_v for s in window])

        def energy_wh(p: np.ndarray) -> float:
            if len(p) < 2:
                return 0.0
            return float(np.sum((p[1:] + p[:-1]) * 0.5 * np.diff(ts)) / 3600.0)

        e_in, e_out = energy_wh(p_in), energy_wh(p_out)
        avg_in, avg_out = float(p_in.mean()), float(p_out.mean())
        if e_in > 1e-9:
            efficiency: Optional[float] = e_out / e_in * 100.0
        elif avg_in > _NO_POWER_W:  # one sample, or zero time span: fall back to instantaneous
            efficiency = avg_out / avg_in * 100.0
        else:
            efficiency = None

        return {
            "window_s": seconds,
            "n_samples": n,
            "span_s": _round(ts[-1] - ts[0], 3),
            "avg_power_in_w": _round(avg_in),
            "min_power_in_w": _round(p_in.min()),
            "max_power_in_w": _round(p_in.max()),
            "avg_power_out_w": _round(avg_out),
            "min_power_out_w": _round(p_out.min()),
            "max_power_out_w": _round(p_out.max()),
            "avg_voltage_v": _round(volts.mean()),
            "energy_in_wh": _round(e_in, 6),
            "energy_out_wh": _round(e_out, 6),
            "efficiency_pct": None if efficiency is None else _round(efficiency, 2),
        }

    def recent_alerts(self, limit: int = 20) -> List[PowerAlert]:
        """Newest first, at most `limit` (the service keeps the last 50)."""
        with self._lock:
            items = list(self._alerts)
        items.reverse()
        return items[: max(0, int(limit))]

    def status(self) -> dict:
        last = self.latest()
        with self._lock:
            count, buffered = self._count, len(self._history)
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "source": getattr(self._source, "name", None),
            "sample_count": count,
            "samples_buffered": buffered,
            "history_size": self._history.maxlen,
            "sample_interval_s": self._interval,
            "last_sample_age_s": None if last is None else _round(self._clock.now() - last.ts, 3),
            "alerts_buffered": len(self._alerts),
        }

    # ------------------------------------------------------------ internals
    def _window(self, seconds: float) -> List[Sample]:
        cutoff = self._clock.now() - seconds
        with self._lock:
            return [s for s in self._history if s.ts >= cutoff]

    def _evaluate(self, s: Sample) -> List[PowerAlert]:
        """Edge-triggered: one alert when a value crosses its limit, then silence until it has
        recovered past the limit by the hysteresis margin. Caller holds self._lock."""
        th = self._thresholds
        h = th.hysteresis
        rules = (
            # kind, value, limit, is_upper_limit
            ("over_power", s.power_out_w, th.max_power_out_w, True),
            ("under_voltage", s.voltage_v, th.min_voltage_v, False),
            ("over_current", s.current_a, th.max_current_a, True),
        )
        fired: List[PowerAlert] = []
        for kind, value, limit, upper in rules:
            breached = self._breached.get(kind, False)
            if upper:
                crossed = value > limit
                recovered = value <= limit * (1.0 - h)
            else:
                crossed = value < limit
                recovered = value >= limit * (1.0 + h)
            if not breached and crossed:
                self._breached[kind] = True
                fired.append(PowerAlert(s.ts, kind, value, limit))
            elif breached and recovered:
                self._breached[kind] = False
        return fired

    def _run(self) -> None:
        next_t = self._clock.monotonic()
        while not self._stop.is_set():
            self.sample_once()
            # Fixed-rate schedule on the monotonic clock: slow reads don't stretch the period.
            next_t += self._interval
            delay = next_t - self._clock.monotonic()
            if delay < -self._interval:  # fell far behind (e.g. suspended): skip, don't burst
                next_t = self._clock.monotonic()
                delay = 0.0
            if self._stop.wait(max(0.0, delay)):
                break
