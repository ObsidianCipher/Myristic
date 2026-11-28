"""Audio service: generates tones, alert patterns and speech entirely in memory.

Nothing here writes to disk. A clip is a float32 numpy array; to_wav() encodes it into
a bytes object (wave + BytesIO) that the API streams to the client or a WebSocket
pushes to the frontend.

Every generated clip is also:
  * pushed to the waveform service on the "audio" channel (so it can be drawn), and
  * logged as metadata only (kind, params, duration) in a small RAM ring, and
  * offered to subscribers (the WebSocket hub will use this to push live alerts).

Text-to-speech is pluggable. EspeakTTS pipes espeak-ng's WAV from stdout straight
into memory; if espeak-ng isn't installed, speech requests raise TTSUnavailable and
alerts simply skip the spoken part.
"""
from __future__ import annotations

import io
import logging
import re
import shutil
import subprocess
import threading
import time
import wave
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict, List, Optional, Protocol, Tuple

import numpy as np

from app.services.waveform_service import WaveformService

log = logging.getLogger("audio")

WAVEFORM_CHANNEL = "audio"
MAX_TEXT_CHARS = 300
MAX_SPEECH_SECONDS = 30.0
FADE_MS = 10

# (frequency Hz, seconds); frequency 0 means silence
ALERT_PATTERNS: Dict[str, List[Tuple[float, float]]] = {
    "low": [(660, 0.20)],
    "medium": [(880, 0.15), (0, 0.08), (880, 0.15)],
    "high": [(880, 0.18), (660, 0.18), (880, 0.18), (660, 0.18), (880, 0.18)],
}
SHAPES = ("sine", "square", "saw", "triangle")


class TTSUnavailable(RuntimeError):
    pass


class TTSEngine(Protocol):
    name: str
    available: bool

    def synthesize(self, text: str, voice: str, speed: int) -> Tuple[np.ndarray, int]:
        """Return (float32 mono samples in [-1, 1], sample_rate)."""
        ...


# ---------------------------------------------------------------- helpers
def parse_wav_bytes(data: bytes) -> Tuple[np.ndarray, int]:
    """Parse a canonical 16-bit PCM WAV held in memory. Tolerates the bogus data-length
    that streaming encoders (espeak --stdout) write, by taking everything after 'data'."""
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a WAV stream")
    channels = int.from_bytes(data[22:24], "little")
    rate = int.from_bytes(data[24:28], "little")
    bits = int.from_bytes(data[34:36], "little")
    if bits != 16 or channels < 1 or rate <= 0:
        raise ValueError(f"unsupported WAV format ({bits}-bit, {channels} ch, {rate} Hz)")
    pos = data.find(b"data", 12)
    if pos < 0:
        raise ValueError("WAV has no data chunk")
    pcm = data[pos + 8:]
    frame_bytes = 2 * channels
    pcm = pcm[: len(pcm) // frame_bytes * frame_bytes]
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        x = x.reshape(-1, channels).mean(axis=1)
    return x, rate


def resample(x: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Linear-interpolation resample; plenty for speech/alerts."""
    if src_rate == dst_rate or len(x) < 2:
        return x.astype(np.float32, copy=False)
    n_out = max(1, int(round(len(x) * dst_rate / src_rate)))
    pos = np.linspace(0, len(x) - 1, n_out)
    return np.interp(pos, np.arange(len(x)), x).astype(np.float32)


_VOICE_RE = re.compile(r"^[A-Za-z0-9_+\-]{1,24}$")


class EspeakTTS:
    name = "espeak"

    def __init__(self) -> None:
        self._bin = shutil.which("espeak-ng") or shutil.which("espeak")
        self.available = self._bin is not None

    def synthesize(self, text: str, voice: str = "en", speed: int = 160) -> Tuple[np.ndarray, int]:
        if not self.available:
            raise TTSUnavailable("espeak-ng is not installed")
        if not _VOICE_RE.match(voice):
            raise ValueError("invalid voice name")
        speed = int(min(max(speed, 80), 300))
        try:
            proc = subprocess.run(
                [self._bin, "--stdout", "--stdin", "-v", voice, "-s", str(speed)],
                input=text.encode("utf-8"), capture_output=True, timeout=20, check=True,
            )
        except (subprocess.SubprocessError, OSError) as e:
            raise TTSUnavailable(f"espeak failed: {e}") from e
        return parse_wav_bytes(proc.stdout)


@dataclass
class AudioClip:
    samples: np.ndarray  # float32 mono
    sample_rate: int
    kind: str  # tone | alert | speech
    params: dict = field(default_factory=dict)

    @property
    def duration_s(self) -> float:
        return len(self.samples) / self.sample_rate

    def to_wav(self) -> bytes:
        pcm = (np.clip(self.samples, -1.0, 1.0) * 32767).astype("<i2")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.sample_rate)
            w.writeframes(pcm.tobytes())
        return buf.getvalue()


ClipCallback = Callable[[AudioClip, dict], None]  # (clip, event metadata)


class AudioService:
    def __init__(
        self,
        waveform: Optional[WaveformService] = None,
        tts: Optional[TTSEngine] = None,
        sample_rate: int = 16000,
        max_seconds: float = 10.0,
        speech_cache_size: int = 32,
        event_history: int = 100,
    ):
        self._waveform = waveform
        self._tts = tts
        self.sample_rate = int(sample_rate)
        self.max_seconds = float(max_seconds)

        self._lock = threading.Lock()
        self._events: Deque[dict] = deque(maxlen=event_history)
        self._next_id = 1
        self._speech_cache: "OrderedDict[tuple, np.ndarray]" = OrderedDict()
        self._speech_cache_size = speech_cache_size
        self._subscribers: List[ClipCallback] = []

    # ------------------------------------------------------------ properties
    @property
    def tts_available(self) -> bool:
        return bool(self._tts and self._tts.available)

    # ------------------------------------------------------------ subscribers
    def subscribe(self, callback: ClipCallback) -> None:
        with self._lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: ClipCallback) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    # ------------------------------------------------------------ generators
    def generate_tone(self, freq_hz: float = 440.0, duration_s: float = 1.0, amplitude: float = 0.5,
                      shape: str = "sine", publish: bool = True) -> AudioClip:
        samples = self._tone(freq_hz, duration_s, amplitude, shape)
        clip = AudioClip(samples, self.sample_rate, "tone", {
            "freq_hz": freq_hz, "duration_s": duration_s, "amplitude": amplitude, "shape": shape,
        })
        return self._finish(clip, publish)

    def generate_alert(self, severity: str = "medium", speak: Optional[str] = None,
                       voice: str = "en", speed: int = 160, publish: bool = True) -> AudioClip:
        """Beep pattern for a severity, optionally followed by spoken text.
        If speech was requested but TTS isn't available, the beeps still play."""
        if severity not in ALERT_PATTERNS:
            raise ValueError(f"severity must be one of {sorted(ALERT_PATTERNS)}")
        parts = []
        for freq, dur in ALERT_PATTERNS[severity]:
            if freq == 0:
                parts.append(np.zeros(int(self.sample_rate * dur), np.float32))
            else:
                parts.append(self._tone(freq, dur, 0.6, "sine"))
        params: dict = {"severity": severity}
        if speak:
            params["text"] = speak
            if self.tts_available:
                parts.append(np.zeros(int(self.sample_rate * 0.15), np.float32))
                parts.append(self._speech(speak, voice, speed))
            else:
                params["speech_skipped"] = True
        clip = AudioClip(np.concatenate(parts), self.sample_rate, "alert", params)
        return self._finish(clip, publish)

    def generate_speech(self, text: str, voice: str = "en", speed: int = 160,
                        publish: bool = True) -> AudioClip:
        samples = self._speech(text, voice, speed)
        clip = AudioClip(samples, self.sample_rate, "speech",
                         {"text": text, "voice": voice, "speed": speed})
        return self._finish(clip, publish)

    # ------------------------------------------------------------ queries
    def recent_events(self, limit: int = 20) -> List[dict]:
        """Newest first. Metadata only; no audio is retained."""
        with self._lock:
            return list(self._events)[::-1][: max(0, limit)]

    def status(self) -> dict:
        with self._lock:
            n = len(self._events)
        return {
            "sample_rate": self.sample_rate,
            "max_seconds": self.max_seconds,
            "tts_engine": getattr(self._tts, "name", None),
            "tts_available": self.tts_available,
            "events_recorded": n,
            "waveform_channel": WAVEFORM_CHANNEL if self._waveform else None,
        }

    # ------------------------------------------------------------ internals
    def _tone(self, freq_hz: float, duration_s: float, amplitude: float, shape: str) -> np.ndarray:
        nyquist = self.sample_rate / 2
        if not (20 <= freq_hz < nyquist):
            raise ValueError(f"freq_hz must be between 20 and {nyquist - 1:.0f}")
        if not (0.01 <= duration_s <= self.max_seconds):
            raise ValueError(f"duration_s must be between 0.01 and {self.max_seconds}")
        if not (0 < amplitude <= 1):
            raise ValueError("amplitude must be in (0, 1]")
        if shape not in SHAPES:
            raise ValueError(f"shape must be one of {list(SHAPES)}")

        n = int(self.sample_rate * duration_s)
        cycles = (np.arange(n) / self.sample_rate) * freq_hz
        if shape == "sine":
            x = np.sin(2 * np.pi * cycles)
        elif shape == "square":
            x = np.sign(np.sin(2 * np.pi * cycles))
        elif shape == "saw":
            x = 2 * (cycles % 1.0) - 1
        else:  # triangle
            x = 2 * np.abs(2 * (cycles % 1.0) - 1) - 1
        x = (amplitude * x).astype(np.float32)

        fade = min(int(self.sample_rate * FADE_MS / 1000), n // 2)  # avoids clicks
        if fade > 0:
            ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
            x[:fade] *= ramp
            x[-fade:] *= ramp[::-1]
        return x

    def _speech(self, text: str, voice: str, speed: int) -> np.ndarray:
        text = (text or "").strip()
        if not text:
            raise ValueError("text must not be empty")
        if len(text) > MAX_TEXT_CHARS:
            raise ValueError(f"text must be at most {MAX_TEXT_CHARS} characters")
        if not self.tts_available:
            raise TTSUnavailable("no text-to-speech engine available (install espeak-ng)")

        key = (text, voice, int(speed))
        with self._lock:
            if key in self._speech_cache:
                self._speech_cache.move_to_end(key)
                return self._speech_cache[key]

        raw, rate = self._tts.synthesize(text, voice, speed)  # type: ignore[union-attr]
        x = resample(raw, rate, self.sample_rate)
        x = x[: int(self.sample_rate * MAX_SPEECH_SECONDS)]

        with self._lock:  # RAM-only LRU
            self._speech_cache[key] = x
            while len(self._speech_cache) > self._speech_cache_size:
                self._speech_cache.popitem(last=False)
        return x

    def _finish(self, clip: AudioClip, publish: bool) -> AudioClip:
        with self._lock:
            event = {
                "id": self._next_id,
                "timestamp": time.time(),
                "kind": clip.kind,
                "duration_s": round(clip.duration_s, 3),
                "params": dict(clip.params),
            }
            self._next_id += 1
            self._events.append(event)
            subs = list(self._subscribers)

        if publish and self._waveform is not None:
            try:
                self._waveform.push_samples(WAVEFORM_CHANNEL, clip.samples, clip.sample_rate)
            except Exception:
                log.exception("could not publish clip to waveform service")
        for cb in subs:
            try:
                cb(clip, event)
            except Exception:
                log.exception("audio subscriber failed")
        return clip
