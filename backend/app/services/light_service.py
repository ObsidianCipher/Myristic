"""Light service: owns the traffic-light state the violation engine depends on.

It turns raw LightSource observations into a smoothed, committed state and keeps a ring of
LightTransition records, so state_at(ts) / red_elapsed_s(ts) can answer "what was the light when
THIS frame was taken?" (the engine evaluates frames with some latency).

  * sim source  : a thread polls the source every poll_interval_s.
  * video source: subscribes to the camera. The camera callback only drops the frame into a
                  bounded size-1 slot (drop-oldest); a worker classifies at most video_fps.

Smoothing: majority vote over the last N observations, and the winning state must hold for
min_dwell_s before it is committed; "unknown" must persist for unknown_dwell_s and is then
reported as unknown (never as the last good colour). A committed change is stamped with the
start of the run of raw observations that caused it. Everything is RAM only.
"""
from __future__ import annotations

import logging
import threading
from collections import Counter, deque
from dataclasses import asdict, dataclass
from typing import Callable, Deque, List, Optional, Tuple

import cv2

from app.events import LIGHT_STATE_CHANGED
from app.sources.base import LIGHT_STATES, LightObservation, LightSource

log = logging.getLogger("light")

LIGHT_ID = "main"


@dataclass(frozen=True)
class LightTransition:
    ts: float  # when the new state began (shared clock)
    prev: str
    state: str
    confidence: float


TransitionCallback = Callable[[LightTransition], None]


class LightModeError(RuntimeError):
    """The requested operation is not available for this kind of light source."""


class LightService:
    def __init__(
        self,
        source: LightSource,
        clock,
        bus,
        camera=None,
        smoothing_frames: int = 5,
        min_dwell_s: float = 0.5,
        history_size: int = 200,
        unknown_dwell_s: Optional[float] = None,
        poll_interval_s: float = 0.1,
        video_fps: float = 5.0,
    ):
        if smoothing_frames < 1:
            raise ValueError("smoothing_frames must be >= 1")
        if min_dwell_s < 0 or poll_interval_s <= 0 or video_fps <= 0 or history_size < 1:
            raise ValueError("min_dwell_s >= 0, poll_interval_s > 0, video_fps > 0, history_size >= 1")
        if source.needs_frames and camera is None:
            raise ValueError(f"light source '{source.name}' needs frames, so a camera is required")
        self._source, self._clock, self._bus, self._camera = source, clock, bus, camera
        self._min_dwell = float(min_dwell_s)
        self._unknown_dwell = float(2 * min_dwell_s if unknown_dwell_s is None else unknown_dwell_s)
        self._poll = float(poll_interval_s)
        self._frame_interval = 1.0 / float(video_fps)

        self._lock = threading.Lock()  # guards everything below up to _subscribers
        self._window: Deque[Tuple[float, str, float]] = deque(maxlen=smoothing_frames)
        self._transitions: Deque[LightTransition] = deque(maxlen=int(history_size))
        self._state = "unknown"
        self._state_since = clock.now()
        self._cand: Optional[str] = None
        self._cand_since = 0.0
        self._run_state: Optional[str] = None  # trailing run of identical raw observations
        self._run_start = 0.0
        self._run_confs: List[float] = []
        self._latest: Optional[LightObservation] = None
        self._raw: Optional[LightObservation] = None
        self._count = 0

        self._subscribers: List[TransitionCallback] = []
        self._sub_lock = threading.Lock()

        self._cond = threading.Condition()  # guards the size-1 frame slot
        self._slot: Optional[Tuple[object, float]] = None
        self._dropped_frames = 0
        self._next_ok = 0.0

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------ lifecycle
    @property
    def source(self) -> LightSource:
        return self._source

    @property
    def is_video(self) -> bool:
        return bool(self._source.needs_frames)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        if self.is_video:
            self._camera.subscribe(self._on_frame)
            target, name = self._video_loop, "light-video"
        else:
            target, name = self._sim_loop, "light-sim"
        self._thread = threading.Thread(target=target, name=name, daemon=True)
        self._thread.start()
        log.info("light service started (source=%s)", self._source.name)

    def stop(self) -> None:
        self._stop.set()
        if self.is_video and self._camera is not None:
            self._camera.unsubscribe(self._on_frame)
        with self._cond:
            self._cond.notify_all()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None
        log.info("light service stopped")

    # ------------------------------------------------------------ subscribers
    def subscribe(self, callback: TransitionCallback) -> None:
        with self._sub_lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: TransitionCallback) -> None:
        with self._sub_lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    # ------------------------------------------------------------ input
    def _on_frame(self, frame, frame_id: int, ts: float) -> None:
        """Runs ON THE CAMERA THREAD: only swap the frame into the slot, never classify."""
        with self._cond:
            if self._slot is not None:
                self._dropped_frames += 1  # newest wins, oldest is dropped
            self._slot = (frame, ts)
            self._cond.notify()

    def _sim_loop(self) -> None:
        while not self._stop.is_set():
            self.process(self._source.observe(None, self._clock.now()))
            self._stop.wait(self._poll)

    def _video_loop(self) -> None:
        while not self._stop.is_set():
            with self._cond:
                self._cond.wait_for(lambda: self._slot is not None or self._stop.is_set(), 0.5)
                item, self._slot = self._slot, None
            if item is None:
                continue
            wait = self._next_ok - self._clock.monotonic()
            if wait > 0:  # at most video_fps; then take the newest frame, not the stale one
                if self._stop.wait(wait):
                    break
                with self._cond:
                    if self._slot is not None:
                        item, self._slot = self._slot, None
            self._next_ok = self._clock.monotonic() + self._frame_interval
            try:
                self.process(self._source.observe(item[0], item[1]))
            except Exception:
                log.exception("light classification failed")

    # ------------------------------------------------------------ smoothing
    def process(self, obs: LightObservation) -> Optional[LightTransition]:
        """Feed one observation. Returns the LightTransition if the committed state changed."""
        tr: Optional[LightTransition] = None
        with self._lock:
            self._count += 1
            self._raw = obs
            self._window.append((obs.ts, obs.state, obs.confidence))
            if obs.state != self._run_state:
                self._run_state, self._run_start, self._run_confs = obs.state, obs.ts, []
            self._run_confs.append(obs.confidence)
            winner = self._vote()
            if winner == self._state:
                self._cand = None
            else:
                if self._cand != winner:
                    self._cand, self._cand_since = winner, obs.ts
                need = self._unknown_dwell if winner == "unknown" else self._min_dwell
                if obs.ts - self._cand_since >= need:
                    tr = self._commit(winner)
            confs = [c for _, s, c in self._window if s == self._state]
            self._latest = LightObservation(self._state, sum(confs) / len(confs) if confs else 0.0, obs.ts)
        if tr is not None:
            self._announce(tr)
        return tr

    def _vote(self) -> str:
        counts = Counter(s for _, s, _ in self._window)
        top = max(counts.values())
        tied = [s for s, n in counts.items() if n == top]
        if self._state in tied:
            return self._state  # ties never flip the state
        last = self._window[-1][1]
        return last if last in tied else tied[0]

    def _commit(self, state: str) -> LightTransition:
        if self._run_state == state:  # the true start of the change, even if the vote lagged
            start, confs = self._run_start, self._run_confs
        else:  # last raw frame was noise: use the newest matching frame in the window
            hits = [(ts, c) for ts, s, c in self._window if s == state]
            start, confs = hits[-1][0], [c for _, c in hits]
        if self._transitions:
            start = max(start, self._transitions[-1].ts)  # history stays ordered
        tr = LightTransition(start, self._state, state, round(sum(confs) / len(confs), 3))
        self._transitions.append(tr)
        self._state, self._state_since, self._cand = state, start, None
        return tr

    def _announce(self, tr: LightTransition) -> None:
        log.info("light %s -> %s (conf %.2f)", tr.prev, tr.state, tr.confidence)
        self._bus.publish(
            LIGHT_STATE_CHANGED,
            {"light_id": LIGHT_ID, "state": tr.state, "previous": tr.prev,
             "confidence": tr.confidence, "ts": tr.ts},
            source="light",
        )
        with self._sub_lock:
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(tr)
            except Exception:
                log.exception("light subscriber failed")

    # ------------------------------------------------------------ queries
    def latest(self) -> Optional[LightObservation]:
        """The smoothed state (state, mean confidence, ts of the last observation), or None."""
        with self._lock:
            return self._latest

    def state_at(self, ts: float) -> str:
        """Committed state at time `ts`; "unknown" if ts predates the recorded history."""
        with self._lock:
            result = "unknown"
            for tr in self._transitions:
                if tr.ts <= ts:
                    result = tr.state
                else:
                    break
            return result

    def red_elapsed_s(self, ts: float) -> Optional[float]:
        """Seconds since red began, as of `ts`; None if the light was not red then."""
        with self._lock:
            started: Optional[float] = None
            for tr in self._transitions:
                if tr.ts > ts:
                    break
                started = tr.ts if tr.state == "red" else None
            return None if started is None else ts - started

    def seconds_in_state(self) -> float:
        with self._lock:
            return max(0.0, self._clock.now() - self._state_since)

    def history(self, limit: int = 20) -> List[LightTransition]:
        """Newest first."""
        with self._lock:
            items = list(self._transitions)
        items.reverse()
        return items[: max(0, int(limit))]

    def state_dict(self) -> Optional[dict]:
        with self._lock:
            latest, since = self._latest, self._state_since
        if latest is None:
            return None
        return {"state": latest.state, "confidence": round(latest.confidence, 3), "ts": latest.ts,
                "since_ts": since, "seconds_in_state": round(max(0.0, self._clock.now() - since), 3),
                "source": self._source.name}

    def status(self) -> dict:
        with self._lock:
            raw, state, n, n_tr = self._raw, self._state, self._count, len(self._transitions)
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "source": self._source.name,
            "state": state,
            "observations": n,
            "transitions": n_tr,
            "frames_dropped": self._dropped_frames,
            "last_raw": None if raw is None else asdict(raw),
            "last_observation_age_s": None if raw is None else round(self._clock.now() - raw.ts, 3),
        }

    # ------------------------------------------------------------ sim control / debug
    def force(self, state: str, duration_s: float) -> None:
        """Override the simulated plan for a while. LightModeError unless the source is a sim;
        ValueError for a bad state or duration."""
        fn = getattr(self._source, "force", None)
        if fn is None:
            raise LightModeError(f"source '{self._source.name}' does not support force")
        fn(state, duration_s)

    def debug_jpeg(self, quality: int = 80) -> Optional[bytes]:
        """Latest camera frame with the ROI and classified colour drawn on it, or None (no
        camera frame yet, or a source that has no overlay)."""
        draw = getattr(self._source, "draw_debug", None)
        if self._camera is None or draw is None:
            return None
        got = self._camera.get_latest()
        if got is None:
            return None
        with self._lock:
            raw, state = self._raw, self._state
        raw_state = raw.state if raw else "unknown"
        label = f"raw:{raw_state} {raw.confidence:.2f} | state:{state}" if raw else f"state:{state}"
        ok, buf = cv2.imencode(".jpg", draw(got[0], raw_state, label), [cv2.IMWRITE_JPEG_QUALITY, quality])
        return buf.tobytes() if ok else None
