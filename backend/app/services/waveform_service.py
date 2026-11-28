"""Waveform service: keeps a rolling in-memory buffer per channel and derives
display data (min/max envelope), level stats and FFT spectrum from it.

Samples come from two places:
  * a SignalSource (simulated now, real sensor later) pulled by a background thread, and
  * push_samples()/push_pcm16() for anything produced in-process, e.g. audio_service
    handing over the alert it just generated, so audio can be shown as a waveform
    without ever being written to disk.

Everything is RAM only. Samples are float32 in [-1, 1].
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Dict, List, Optional

import numpy as np

from app.sources.base import SignalSource

log = logging.getLogger("waveform")

# (channel, chunk, sample_rate, timestamp)
ChunkCallback = Callable[[str, np.ndarray, int, float], None]


class _Channel:
    """Fixed-size ring buffer."""

    def __init__(self, name: str, sample_rate: int, seconds: float):
        self.name = name
        self.sample_rate = int(sample_rate)
        self.capacity = max(1, int(self.sample_rate * seconds))
        self.buf = np.zeros(self.capacity, np.float32)
        self.total = 0  # samples ever written
        self.last_ts = 0.0
        self.lock = threading.Lock()

    def write(self, x: np.ndarray, ts: float) -> None:
        with self.lock:
            if len(x) > self.capacity:  # keep only what fits
                self.total += len(x) - self.capacity
                x = x[-self.capacity:]
            idx = np.arange(self.total, self.total + len(x)) % self.capacity
            self.buf[idx] = x
            self.total += len(x)
            self.last_ts = ts

    def read_last(self, n: int) -> np.ndarray:
        with self.lock:
            n = max(0, min(n, self.total, self.capacity))
            idx = np.arange(self.total - n, self.total) % self.capacity
            return self.buf[idx].copy()

    def buffered_seconds(self) -> float:
        with self.lock:
            return min(self.total, self.capacity) / self.sample_rate


def _to_float32(samples) -> np.ndarray:
    a = np.asarray(samples)
    if a.dtype == np.int16:
        return a.astype(np.float32) / 32768.0
    if np.issubdtype(a.dtype, np.floating):
        return np.clip(a, -1.0, 1.0).astype(np.float32)
    raise TypeError(f"unsupported sample dtype {a.dtype}; use float or int16")


def _envelope(x: np.ndarray, max_points: int):
    """Downsample to <= max_points buckets, keeping each bucket's min and max so
    peaks are never lost when drawing."""
    n = len(x)
    if n == 0:
        return [], []
    if n <= max_points:
        v = np.round(x, 4).tolist()
        return v, v
    edges = np.linspace(0, n, max_points + 1).astype(int)
    mins = np.minimum.reduceat(x, edges[:-1])
    maxs = np.maximum.reduceat(x, edges[:-1])
    return np.round(mins, 4).tolist(), np.round(maxs, 4).tolist()


class WaveformService:
    def __init__(self, source: Optional[SignalSource] = None,
                 buffer_seconds: float = 30.0, chunk_ms: int = 50):
        self._source = source
        self._buffer_seconds = buffer_seconds
        self._chunk_s = max(0.005, chunk_ms / 1000.0)

        self._channels: Dict[str, _Channel] = {}
        self._reg_lock = threading.Lock()
        self._subscribers: List[ChunkCallback] = []
        self._sub_lock = threading.Lock()

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        if self._source is not None:
            for name, rate in self._source.channels.items():
                self._ensure_channel(name, rate)
        self._stop.clear()
        self._running = True
        if self._source is not None:
            self._thread = threading.Thread(target=self._run, name="waveform-source", daemon=True)
            self._thread.start()
        log.info("waveform service started (source=%s)", getattr(self._source, "name", "none"))

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None
        self._running = False
        log.info("waveform service stopped")

    # ------------------------------------------------------------ subscribers
    def subscribe(self, callback: ChunkCallback) -> None:
        with self._sub_lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: ChunkCallback) -> None:
        with self._sub_lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    # ------------------------------------------------------------ ingest
    def push_samples(self, channel: str, samples, sample_rate: int) -> None:
        """Add samples (float array or int16 PCM array) to a channel, creating it if needed."""
        x = _to_float32(samples)
        self._ingest(channel, x, int(sample_rate))

    def push_pcm16(self, channel: str, data: bytes, sample_rate: int) -> None:
        """Add little-endian 16-bit mono PCM bytes (e.g. the body of an in-memory WAV)."""
        self.push_samples(channel, np.frombuffer(data, dtype="<i2"), sample_rate)

    # ------------------------------------------------------------ queries
    def channels(self) -> List[dict]:
        with self._reg_lock:
            chans = list(self._channels.values())
        return [
            {"name": c.name, "sample_rate": c.sample_rate,
             "seconds_buffered": round(c.buffered_seconds(), 2)}
            for c in chans
        ]

    def has_channel(self, channel: str) -> bool:
        with self._reg_lock:
            return channel in self._channels

    def get_waveform(self, channel: str, seconds: float = 2.0, max_points: int = 500) -> dict:
        ch = self._get(channel)
        x = ch.read_last(int(seconds * ch.sample_rate))
        mins, maxs = _envelope(x, max(2, max_points))
        return {
            "channel": channel,
            "sample_rate": ch.sample_rate,
            "n_samples": int(len(x)),
            "duration_s": round(len(x) / ch.sample_rate, 3),
            "timestamp": ch.last_ts,
            "min": mins,
            "max": maxs,
        }

    def get_stats(self, channel: str, seconds: float = 0.5) -> dict:
        ch = self._get(channel)
        x = ch.read_last(int(seconds * ch.sample_rate))
        if len(x) == 0:
            return {"channel": channel, "n_samples": 0, "rms": 0.0, "peak": 0.0, "dbfs": None}
        rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
        peak = float(np.max(np.abs(x)))
        return {
            "channel": channel,
            "n_samples": int(len(x)),
            "rms": round(rms, 5),
            "peak": round(peak, 5),
            "dbfs": round(20 * np.log10(max(rms, 1e-9)), 2),
        }

    def get_spectrum(self, channel: str, n_fft: int = 1024) -> dict:
        """Hann-windowed FFT of the newest n_fft samples. Magnitudes are amplitude-scaled,
        so a sine of amplitude 0.5 shows a peak of ~0.5."""
        ch = self._get(channel)
        x = ch.read_last(n_fft)
        if len(x) < n_fft:
            x = np.pad(x, (0, n_fft - len(x)))
        w = np.hanning(n_fft)
        mag = 2.0 * np.abs(np.fft.rfft(x * w)) / w.sum()
        freqs = np.fft.rfftfreq(n_fft, 1.0 / ch.sample_rate)
        dominant = float(freqs[1 + int(np.argmax(mag[1:]))]) if len(mag) > 1 else 0.0
        return {
            "channel": channel,
            "sample_rate": ch.sample_rate,
            "n_fft": n_fft,
            "dominant_hz": round(dominant, 2),
            "freqs": np.round(freqs, 2).tolist(),
            "magnitude": np.round(mag, 5).tolist(),
        }

    def status(self) -> dict:
        return {
            "running": self._running,
            "source": getattr(self._source, "name", None),
            "channels": self.channels(),
            "buffer_seconds": self._buffer_seconds,
        }

    # ------------------------------------------------------------ internals
    def _get(self, channel: str) -> _Channel:
        with self._reg_lock:
            ch = self._channels.get(channel)
        if ch is None:
            raise KeyError(channel)
        return ch

    def _ensure_channel(self, name: str, sample_rate: int) -> _Channel:
        with self._reg_lock:
            ch = self._channels.get(name)
            if ch is None:
                ch = _Channel(name, sample_rate, self._buffer_seconds)
                self._channels[name] = ch
            elif ch.sample_rate != sample_rate:
                raise ValueError(
                    f"channel '{name}' already exists at {ch.sample_rate} Hz, got {sample_rate} Hz"
                )
        return ch

    def _ingest(self, channel: str, x: np.ndarray, sample_rate: int) -> None:
        if len(x) == 0:
            return
        ch = self._ensure_channel(channel, sample_rate)
        now = time.time()
        ch.write(x, now)
        with self._sub_lock:
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(channel, x, sample_rate, now)
            except Exception:
                log.exception("waveform subscriber failed")

    def _run(self) -> None:
        assert self._source is not None
        t0 = time.monotonic()
        produced = {name: 0 for name in self._source.channels}
        while not self._stop.is_set():
            elapsed = time.monotonic() - t0
            for name, rate in self._source.channels.items():
                due = int(elapsed * rate) - produced[name]
                if due <= 0:
                    continue
                due = min(due, rate)  # after a long stall, don't flood: cap at 1 s
                try:
                    x = self._source.read(name, due)
                except Exception:
                    log.exception("signal source read failed (%s)", name)
                    continue
                produced[name] += due
                self._ingest(name, _to_float32(x), rate)
            self._stop.wait(self._chunk_s)
