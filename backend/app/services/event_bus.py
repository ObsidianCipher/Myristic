"""Event bus: owns topic routing, per-subscriber delivery queues/threads and a RAM history ring.

Design: one bounded queue plus one worker thread PER subscriber (not a shared
dispatcher). A slow or failing subscriber can then only ever stall its own
thread; publishers just append to deques and never wait. Order is preserved per
subscriber because each has exactly one consumer. Everything is RAM only.
"""
from __future__ import annotations

import dataclasses
import itertools
import logging
import re
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional, Protocol

log = logging.getLogger("event_bus")

_PATTERN_RE = re.compile(r"^(\*|[A-Za-z0-9_\-]+(\.[A-Za-z0-9_\-]+)*(\.\*)?)$")


class _Clock(Protocol):
    def now(self) -> float: ...
    def epoch_ms(self) -> int: ...


@dataclass(frozen=True)
class Event:
    id: str
    topic: str
    ts: float
    source: str
    payload: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"id": self.id, "topic": self.topic, "ts": self.ts,
                "source": self.source, "payload": self.payload}


EventCallback = Callable[[Event], None]


def valid_pattern(pattern: str) -> bool:
    return bool(pattern) and _PATTERN_RE.match(pattern) is not None


def topic_matches(pattern: str, topic: str) -> bool:
    if pattern == "*":
        return True
    if pattern.endswith(".*"):
        return topic.startswith(pattern[:-1])  # keeps the trailing dot
    return pattern == topic


class _Subscriber:
    def __init__(self, name: str, pattern: str, callback: EventCallback, size: int):
        self.name, self.pattern, self.callback = name, pattern, callback
        self.queue: Deque[Event] = deque()
        self.size = max(1, size)
        self.cond = threading.Condition()
        self.dropped = 0
        self.errors = 0
        self.thread: Optional[threading.Thread] = None
        self.stopping = False

    def offer(self, ev: Event) -> None:
        with self.cond:
            if len(self.queue) >= self.size:
                self.queue.popleft()
                self.dropped += 1
            self.queue.append(ev)
            self.cond.notify()


class EventBus:
    def __init__(self, clock: _Clock, history_size: int = 500, queue_size: int = 1000):
        self._clock = clock
        self._queue_size = queue_size
        self._history: Deque[Event] = deque(maxlen=max(1, history_size))
        self._lock = threading.Lock()
        self._subs: List[_Subscriber] = []
        self._counter = itertools.count(1)
        self._published = 0
        self._topic_counts: Dict[str, int] = {}
        self._running = False

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            subs = list(self._subs)
        for s in subs:
            self._spawn(s)
        log.info("event bus started")

    def stop(self, drain_timeout: float = 1.0) -> None:
        with self._lock:
            if not self._running:
                return
            self._running = False
            subs = list(self._subs)
        for s in subs:
            self._halt(s, drain_timeout)
        log.info("event bus stopped")

    def _spawn(self, s: _Subscriber) -> None:
        if s.thread and s.thread.is_alive():
            return
        s.stopping = False
        s.thread = threading.Thread(target=self._worker, args=(s,),
                                    name=f"bus-{s.name}", daemon=True)
        s.thread.start()

    def _halt(self, s: _Subscriber, drain_timeout: float) -> None:
        with s.cond:
            s.stopping = True
            s.cond.notify_all()
        t = s.thread
        if t:
            t.join(timeout=drain_timeout + 1.0)
            s.thread = None

    # ------------------------------------------------------------ pub / sub
    def publish(self, topic: str, payload: Optional[dict] = None, source: str = "") -> Event:
        """Never blocks and never raises into the caller."""
        try:
            ts = float(self._clock.now())
            eid = f"{int(self._clock.epoch_ms())}-{next(self._counter):06d}"
        except Exception:
            log.exception("clock failed while publishing %s", topic)
            ts, eid = 0.0, f"0-{next(self._counter):06d}"
        ev = Event(eid, str(topic), ts, str(source), dict(payload or {}))
        try:
            with self._lock:
                self._history.append(ev)
                self._published += 1
                self._topic_counts[ev.topic] = self._topic_counts.get(ev.topic, 0) + 1
                targets = [s for s in self._subs if topic_matches(s.pattern, ev.topic)]
            for s in targets:
                s.offer(ev)
        except Exception:
            log.exception("publish failed for %s", topic)
        return ev

    def subscribe(self, pattern: str, callback: EventCallback, name: Optional[str] = None) -> None:
        if not valid_pattern(pattern):
            raise ValueError(f"invalid topic pattern '{pattern}'")
        s = _Subscriber(name or getattr(callback, "__name__", "subscriber"),
                        pattern, callback, self._queue_size)
        with self._lock:
            self._subs.append(s)
            running = self._running
        if running:
            self._spawn(s)

    def unsubscribe(self, callback: EventCallback) -> None:
        with self._lock:
            gone = [s for s in self._subs if s.callback == callback]
            self._subs = [s for s in self._subs if s.callback != callback]
        for s in gone:
            self._halt(s, 0.0)

    def _worker(self, s: _Subscriber) -> None:
        while True:
            with s.cond:
                while not s.queue and not s.stopping:
                    s.cond.wait()
                if not s.queue:
                    return  # stopping and drained
                ev = s.queue.popleft()
            try:
                s.callback(ev)
            except Exception:
                s.errors += 1
                log.exception("event subscriber '%s' failed on %s", s.name, ev.topic)

    # ------------------------------------------------------------ inspection
    def recent(self, topic_pattern: Optional[str] = None, limit: int = 50) -> List[Event]:
        with self._lock:
            items = list(self._history)
        out: List[Event] = []
        for ev in reversed(items):
            if topic_pattern is None or topic_matches(topic_pattern, ev.topic):
                out.append(ev)
                if len(out) >= limit:
                    break
        return out

    def history_since(self, event_id: str, patterns: list[str]) -> tuple[list[Event], bool]:
        """Return matching retained events after event_id and whether history has a gap."""
        with self._lock:
            items = list(self._history)
        position = next((index for index, event in enumerate(items)
                         if event.id == event_id), None)
        if position is None:
            return [], True
        matching = [
            event for event in items[position + 1:]
            if any(topic_matches(pattern, event.topic) for pattern in patterns)
        ]
        return matching, False

    def stats(self) -> dict:
        with self._lock:
            subs = list(self._subs)
            published, counts, running = self._published, dict(self._topic_counts), self._running
        return {
            "running": running,
            "published": published,
            "topics": counts,
            "history": len(self._history),
            "subscribers": [
                {"name": s.name, "pattern": s.pattern, "queued": len(s.queue),
                 "dropped": s.dropped, "errors": s.errors}
                for s in subs
            ],
        }


def bridge_power_alerts(power: Any, bus: EventBus) -> Callable[[Any], None]:
    """Publish every PowerService alert on the bus as system.power_alert.

    Returns the callback so the caller can power.unsubscribe_alerts() it on shutdown.
    """
    from app.events import SYSTEM_POWER_ALERT

    def on_alert(alert: Any) -> None:
        payload = dataclasses.asdict(alert) if dataclasses.is_dataclass(alert) else dict(alert)
        bus.publish(SYSTEM_POWER_ALERT, payload, source="power")

    power.subscribe_alerts(on_alert)
    return on_alert
