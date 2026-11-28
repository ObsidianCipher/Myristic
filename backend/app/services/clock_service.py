"""Clock service: the single time source for the whole backend, so every timestamp is
consistent and tests can control time.

It owns:
  * wall-clock time (epoch seconds, UTC datetimes, local datetimes in a configurable IANA zone),
  * a monotonic clock plus the service's uptime,
  * an artificial offset (set_offset) for simulating clock skew in the prototype, and
  * an optional 1 Hz tick: start() launches a thread that hands a snapshot() to every subscriber
    once per second, aligned to the second boundary and without drift.

time_fn / monotonic_fn are injectable so tests can fake time. Everything is RAM only.

NOTE: camera_service, waveform_service and audio_service still call time.time() directly; they
could take a ClockService and call clock.now() instead (see the comment in app/deps.py).
"""
from __future__ import annotations

import logging
import math
import threading
import time
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

log = logging.getLogger("clock")

TickCallback = Callable[[Dict], None]

_EPOCH = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)
_TICK_PAD_S = 0.001  # land just after the boundary so an early wake-up can't fire twice


def _load_zone(name: str) -> ZoneInfo:
    """Validate an IANA zone name. Always raises ValueError for anything unusable."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("timezone must be a non-empty IANA zone name, e.g. 'Asia/Kolkata'")
    name = name.strip()
    try:
        return ZoneInfo(name)
    except Exception as e:  # ZoneInfoNotFoundError (a KeyError), ValueError, OSError, ...
        raise ValueError(f"unknown timezone '{name}'") from e


def seconds_to_next_boundary(t: float) -> float:
    """Seconds from `t` to the next whole second (a full 1.0 if `t` is exactly on one).
    Computed from the clock value itself, so a late tick never shifts the following ones."""
    return (math.floor(t) + 1) - t


class ClockService:
    def __init__(
        self,
        time_fn: Callable[[], float] = time.time,
        monotonic_fn: Callable[[], float] = time.monotonic,
        timezone: str = "UTC",
        offset_s: float = 0.0,
    ):
        self._time_fn = time_fn
        self._monotonic_fn = monotonic_fn
        self._tz = _load_zone(timezone)
        self._tz_name = self._tz.key or timezone.strip()
        self._offset_s = self._checked_offset(offset_s)
        self._t0 = monotonic_fn()
        self._lock = threading.Lock()  # guards tz / offset

        self._subscribers: List[TickCallback] = []
        self._sub_lock = threading.Lock()

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------ lifecycle (tick thread)
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="clock-tick", daemon=True)
        self._thread.start()
        log.info("clock service started (timezone=%s)", self._tz_name)

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None
        log.info("clock service stopped")

    # ------------------------------------------------------------ subscribers
    def subscribe(self, callback: TickCallback) -> None:
        """callback(snapshot_dict) is called once per second while the service is running."""
        with self._sub_lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: TickCallback) -> None:
        with self._sub_lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    # ------------------------------------------------------------ time
    def now(self) -> float:
        """Epoch seconds (UTC), including the simulated offset."""
        return float(self._time_fn()) + self._offset_s

    def now_utc(self) -> datetime:
        return datetime.fromtimestamp(self.now(), tz=dt_timezone.utc)

    def now_local(self) -> datetime:
        return self.now_utc().astimezone(self._tz)

    def iso(self) -> str:
        """ISO-8601 UTC with millisecond precision, e.g. 2023-11-14T22:13:20.123Z."""
        return self._iso_from_ms(self.epoch_ms())

    def epoch_ms(self) -> int:
        return self._ms(self.now())

    def monotonic(self) -> float:
        return float(self._monotonic_fn())

    def uptime_s(self) -> float:
        return self.monotonic() - self._t0

    # ------------------------------------------------------------ configuration
    def set_timezone(self, name: str) -> None:
        """Switch the local zone. Raises ValueError (and changes nothing) for an unknown zone."""
        tz = _load_zone(name)
        with self._lock:
            self._tz = tz
            self._tz_name = tz.key or name.strip()
        log.info("timezone set to %s", self._tz_name)

    def set_offset(self, seconds: float) -> None:
        """Add a fixed offset to now() to simulate clock skew. Raises ValueError for NaN/inf."""
        value = self._checked_offset(seconds)
        with self._lock:
            self._offset_s = value
        log.info("clock offset set to %.3f s", value)

    @property
    def timezone(self) -> str:
        return self._tz_name

    @property
    def offset_s(self) -> float:
        return self._offset_s

    # ------------------------------------------------------------ queries
    def snapshot(self) -> dict:
        """One consistent reading: every field is derived from a single now() call."""
        t = self.now()
        ms = self._ms(t)
        utc = datetime.fromtimestamp(t, tz=dt_timezone.utc)
        with self._lock:
            tz, tz_name, offset = self._tz, self._tz_name, self._offset_s
        local = utc.astimezone(tz)
        utc_off = local.utcoffset() or timedelta(0)
        return {
            "utc_iso": self._iso_from_ms(ms),
            "local_iso": local.isoformat(timespec="milliseconds"),
            "timezone": tz_name,
            "utc_offset_minutes": int(utc_off.total_seconds() // 60),
            "epoch_ms": ms,
            "uptime_s": round(self.uptime_s(), 3),
            "offset_s": offset,
        }

    def status(self) -> dict:
        with self._sub_lock:
            n_subs = len(self._subscribers)
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "timezone": self._tz_name,
            "offset_s": self._offset_s,
            "subscribers": n_subs,
        }

    # ------------------------------------------------------------ internals
    @staticmethod
    def _checked_offset(seconds: float) -> float:
        value = float(seconds)
        if not math.isfinite(value):
            raise ValueError("offset must be a finite number of seconds")
        return value

    @staticmethod
    def _ms(t: float) -> int:
        return int(round(t * 1000.0))

    @staticmethod
    def _iso_from_ms(ms: int) -> str:
        dt = _EPOCH + timedelta(milliseconds=ms)  # integer math: no float rounding surprises
        return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def _run(self) -> None:
        while not self._stop.is_set():
            # Recomputed from the clock every time (never a fixed sleep(1.0)), so there is no
            # drift, and a set_offset() jump just re-aligns the next tick.
            delay = seconds_to_next_boundary(self.now()) + _TICK_PAD_S
            if self._stop.wait(delay):
                break
            snap = self.snapshot()
            with self._sub_lock:
                subs = list(self._subscribers)
            for cb in subs:
                try:
                    cb(dict(snap))
                except Exception:
                    log.exception("clock subscriber failed")
