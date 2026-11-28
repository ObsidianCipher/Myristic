"""In-memory, logging, and test audio outputs."""
from __future__ import annotations

import collections
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Optional

from app.sources.base import PlayResult

log = logging.getLogger("audio_output")

class LogOutput:
    name = "log"

    def __init__(self, clock=None):
        self.clock = clock

    def play(self, clip) -> PlayResult:
        now = self.clock.now() if self.clock else time.monotonic()
        log.info("audio output text [%s]: %s", clip.params.get("lang", "en"),
                 clip.params.get("text", ""))
        return PlayResult(now, now + clip.duration_s)


class FakeOutput:
    def __init__(self, name="fake", clock=None, duration_s: float = 0.0):
        self.name = name
        self.clock = clock
        self.duration_s = max(0.0, float(duration_s))
        self.plays = []
        self._lock = threading.Lock()

    def play(self, clip) -> PlayResult:
        start = self.clock.now() if self.clock else time.monotonic()
        if self.duration_s:
            time.sleep(self.duration_s)
        end = self.clock.now() if self.clock else start + self.duration_s
        clip_id = str(clip.params.get("announcement_id", "")) or None
        with self._lock:
            self.plays.append({"clip": clip, "start": start, "end": end})
        return PlayResult(start, end, clip_id)


@dataclass(frozen=True)
class BrowserClip:
    id: str
    wav: bytes
    metadata: dict
    expires_ts: float


class BrowserOutput:
    """Bounded RAM-only WAV store and condition-backed SSE event queue."""

    name = "browser"

    def __init__(self, clock=None, ttl_s: float = 60.0, max_clips: int = 100):
        self.clock = clock
        self.ttl_s = max(0.1, float(ttl_s))
        self.max_clips = max(1, int(max_clips))
        self._clips: collections.OrderedDict[str, BrowserClip] = collections.OrderedDict()
        self._events = collections.deque(maxlen=max(10, self.max_clips * 2))
        self._condition = threading.Condition()

    def play(self, clip) -> PlayResult:
        now = self.clock.now() if self.clock else time.monotonic()
        clip_id = str(clip.params.get("announcement_id") or uuid.uuid4().hex)
        metadata = {
            "id": clip_id,
            "url": f"/announce/clips/{clip_id}.wav",
            "text": clip.params.get("text", ""),
            "lang": clip.params.get("lang", "en"),
            "duration_s": clip.duration_s,
        }
        wav = clip.to_wav()
        with self._condition:
            self._expire(now)
            self._clips[clip_id] = BrowserClip(clip_id, wav, metadata, now + self.ttl_s)
            self._clips.move_to_end(clip_id)
            while len(self._clips) > self.max_clips:
                self._clips.popitem(last=False)
            self._events.append(metadata)
            self._condition.notify_all()
        return PlayResult(now, now + clip.duration_s, clip_id)

    def get(self, clip_id: str) -> Optional[bytes]:
        now = self.clock.now() if self.clock else time.monotonic()
        with self._condition:
            self._expire(now)
            clip = self._clips.get(clip_id)
            return clip.wav if clip else None

    def next_event(self, timeout_s: float = 15.0) -> Optional[dict]:
        deadline = time.monotonic() + max(0.0, timeout_s)
        with self._condition:
            while not self._events:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)
            while self._events:
                event = self._events.popleft()
                if event["id"] in self._clips:
                    return event
            return None

    def _expire(self, now: float) -> None:
        expired = [key for key, clip in self._clips.items() if clip.expires_ts <= now]
        for key in expired:
            self._clips.pop(key, None)

    def status(self) -> dict:
        now = self.clock.now() if self.clock else time.monotonic()
        with self._condition:
            self._expire(now)
            return {"name": self.name, "clips": len(self._clips),
                    "capacity": self.max_clips, "ttl_s": self.ttl_s,
                    "pending_events": len(self._events)}
