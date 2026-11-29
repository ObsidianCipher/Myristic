"""Priority-queued, non-overlapping public warning generation and playback."""
from __future__ import annotations

import heapq
import itertools
import logging
import threading
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from dataclasses import dataclass, field

import numpy as np

from app.events import ANNOUNCE_DROPPED, ANNOUNCE_PLAYED, ANNOUNCE_QUEUED
from app.nlg.text import render_warning, supported_languages
from app.services.audio_service import AudioClip, TTSUnavailable

log = logging.getLogger("announcements")
_PRIORITY = {"red_light_jump": 3, "stop_line_encroachment": 2, "zebra_encroachment": 1}


@dataclass(frozen=True)
class Announcement:
    id: str
    violation_id: str | None
    track_id: int | None
    lang: str
    text: str
    priority: int
    created_ts: float
    expires_ts: float
    zone: str
    speaker_ids: tuple[str, ...]
    violation_ts: float
    enriched_ts: float
    timings: dict = field(default_factory=dict)
    test: bool = False

    def metadata(self) -> dict:
        return {
            "announcement_id": self.id, "violation_id": self.violation_id,
            "track_id": self.track_id, "language": self.lang, "text": self.text,
            "priority": self.priority, "zone": self.zone,
            "speaker_ids": list(self.speaker_ids), "queued_ts": self.created_ts,
            "expires_ts": self.expires_ts,
        }


class _OutputQueue:
    def __init__(self, output, max_size: int, owner):
        self.output = output
        self.max_size = max(1, int(max_size))
        self.owner = owner
        self.heap = []
        self.condition = threading.Condition()
        self.stopping = False
        self.thread = None

    def start(self):
        self.stopping = False
        self.thread = threading.Thread(target=self._run, name=f"announce-{self.output.name}",
                                       daemon=True)
        self.thread.start()

    def offer(self, announcement: Announcement) -> bool:
        with self.condition:
            if self.stopping:
                self.owner._drop(announcement, "service_stopped", queued=False)
                return False
            entry = (-announcement.priority, next(self.owner._sequence), announcement)
            if len(self.heap) >= self.max_size:
                lowest_index = max(range(len(self.heap)),
                                   key=lambda i: (self.heap[i][0], -self.heap[i][1]))
                lowest = self.heap[lowest_index]
                if announcement.priority <= lowest[2].priority:
                    self.owner._drop(announcement, "queue_full", queued=False)
                    return False
                self.heap[lowest_index] = self.heap[-1]
                self.heap.pop()
                heapq.heapify(self.heap)
                self.owner._drop(lowest[2], "queue_full")
            heapq.heappush(self.heap, entry)
            self.owner._queued(announcement)
            self.condition.notify()
            return True

    def stop(self):
        with self.condition:
            self.stopping = True
            while self.heap:
                _, _, item = heapq.heappop(self.heap)
                self.owner._drop(item, "service_stopped")
            self.condition.notify_all()
        if self.thread:
            self.thread.join(timeout=10)

    def _run(self):
        while True:
            with self.condition:
                while not self.heap and not self.stopping:
                    self.condition.wait()
                if self.stopping:
                    return
                _, _, announcement = heapq.heappop(self.heap)
            try:
                self.owner._play(self.output, announcement)
            except Exception as exc:
                log.exception("unexpected announcement worker failure")
                self.owner._drop(announcement, f"worker_error:{exc}")


class AnnouncementService:
    def __init__(self, bus, audio, tts_router, outputs: dict, zones, clock,
                 routing: dict | None = None, languages=("en", "hi", "ta"),
                 max_age_s: float = 10, queue_max: int = 20):
        self.bus, self.audio, self.tts_router = bus, audio, tts_router
        if isinstance(outputs, dict):
            self.outputs = dict(outputs)
        else:
            self.outputs = {output.name: output for output in outputs}
        self.zones, self.clock = zones, clock
        self.routing = routing or {}
        self.languages = tuple(languages)
        self.max_age_s = max(0.0, float(max_age_s))
        self.queue_max = max(1, int(queue_max))
        self._queues = {}
        self._unique_queues = []
        queues_by_identity = {}
        for name, output in self.outputs.items():
            output_queue = queues_by_identity.get(id(output))
            if output_queue is None:
                output_queue = _OutputQueue(output, self.queue_max, self)
                queues_by_identity[id(output)] = output_queue
                self._unique_queues.append(output_queue)
            self._queues[name] = output_queue
        self._sequence = itertools.count()
        self._callback = self._on_enriched
        self._started = False
        self._lock = threading.RLock()
        self._seen: set[tuple[str, int | None]] = set()
        self._violations: OrderedDict[str, dict] = OrderedDict()
        self._log = deque(maxlen=500)
        self._stages: dict[str, list[float]] = defaultdict(list)
        self._counts = {"queued": 0, "played": 0, "dropped": 0, "tts_fallbacks": 0}
        self._pending = 0

    def start(self):
        with self._lock:
            if self._started:
                return
            self._started = True
        for output_queue in self._unique_queues:
            output_queue.start()
        self.bus.subscribe("violation.*", self._callback, name="announcements")

    def stop(self):
        self.bus.unsubscribe(self._callback)
        for output_queue in self._unique_queues:
            output_queue.stop()
        with self._lock:
            self._started = False

    def _on_enriched(self, event):
        if event.topic == "violation.detected":
            violation_id = str(event.payload.get("id") or event.payload.get("violation_id") or "")
            if violation_id:
                with self._lock:
                    self._violations[violation_id] = dict(event.payload)
                    self._violations.move_to_end(violation_id)
                    while len(self._violations) > 500:
                        self._violations.popitem(last=False)
            return
        if event.topic != "violation.enriched":
            return
        payload = dict(event.payload)
        violation_id = str(payload.get("violation_id") or payload.get("id") or "")
        with self._lock:
            original = dict(self._violations.get(violation_id, {}))
        payload = {**original, **payload}
        violation = payload.get("violation")
        if isinstance(violation, dict):
            payload = {**violation, **payload}
        payload.setdefault("id", payload.get("violation_id", ""))
        payload.setdefault("type", "other")
        payload.setdefault("vehicle_class", "other")
        payload.setdefault("plate_status", "unverified")
        payload.setdefault("attributes", {})
        self.enqueue_violation(payload, event.ts)

    def enqueue_violation(self, payload: dict, enriched_ts: float | None = None) -> list[str]:
        violation_id = str(payload.get("violation_id") or payload.get("id") or "")
        if not violation_id:
            self._drop_payload(payload, "missing_violation_id")
            return []
        track_id = payload.get("track_id")
        track_id = int(track_id) if track_id is not None else None
        key = (violation_id, track_id)
        with self._lock:
            if key in self._seen:
                self._drop_payload(payload, "duplicate")
                return []
            self._seen.add(key)
        violation_type = str(payload.get("type", ""))
        priority = _PRIORITY.get(violation_type, 0)
        zone_id, zone = self._zone_info(payload)
        targets = self._route(zone, self.languages, zone_id)
        now = self.clock.now()
        violation_ts = float(payload.get("ts", now))
        enriched_ts = float(enriched_ts if enriched_ts is not None else payload.get("enriched_ts", now))
        expires_ts = violation_ts + self.max_age_s
        if now > expires_ts:
            self._drop_payload(payload, "expired")
            return []
        if not targets:
            self._drop_payload(payload, "no_speaker_route")
            return []
        announcement_ids = []
        for output_name, lang in targets:
            try:
                text = render_warning({**payload, "zone": zone}, lang)
            except ValueError as exc:
                self._drop_payload(payload, f"invalid_language:{exc}")
                continue
            announcement = Announcement(
                id=uuid.uuid4().hex,
                violation_id=violation_id,
                track_id=track_id,
                lang=lang,
                text=text,
                priority=priority,
                created_ts=now,
                expires_ts=expires_ts,
                zone=zone,
                speaker_ids=(output_name,),
                violation_ts=violation_ts,
                enriched_ts=enriched_ts,
                timings={"text_ready_ts": now},
            )
            target_queue = self._queues.get(output_name)
            if target_queue is None or not target_queue.offer(announcement):
                continue
            announcement_ids.append(announcement.id)
        return announcement_ids

    def enqueue_test(self, lang: str, text: str, zone: str = "") -> list[str]:
        if lang not in self.languages or lang not in supported_languages():
            raise ValueError(f"unsupported announcement language: {lang}")
        if not isinstance(text, str) or not text.strip() or len(text) > 300:
            raise ValueError("text must contain 1 to 300 characters")
        now = self.clock.now()
        targets = self._route(zone, (lang,))
        results = []
        announcement = Announcement(
            id=uuid.uuid4().hex, violation_id=None, track_id=None,
            lang=lang, text=text.strip(), priority=2, created_ts=now,
            expires_ts=now + self.max_age_s, zone=zone, speaker_ids=(),
            violation_ts=now, enriched_ts=now, timings={"text_ready_ts": now}, test=True,
        )
        for output_name, routed_lang in targets:
            item = Announcement(**{**announcement.__dict__, "lang": routed_lang,
                                   "speaker_ids": (output_name,)})
            queue = self._queues.get(output_name)
            if queue and queue.offer(item):
                results.append(item.id)
        return results

    def _zone_info(self, payload: dict) -> tuple[str, str]:
        explicit = str(payload.get("zone") or payload.get("zone_name") or "")
        zone_ids = payload.get("zone_ids") or []
        if not zone_ids:
            return explicit, explicit
        zone_id = str(zone_ids[0])
        try:
            scene = self.zones.get_scene(str(payload.get("camera_id", "cam0")))
            found = next((item for item in scene.zones if item.id == zone_id), None)
            return zone_id, explicit or (found.name if found else zone_id)
        except (KeyError, AttributeError):
            return zone_id, explicit or zone_id

    def _route(self, zone: str, preferred_languages, zone_id: str = "") -> list[tuple[str, str]]:
        route = self.routing.get(zone_id) or self.routing.get(zone) or self.routing.get("*") or {}
        if isinstance(route, dict) and "speakers" in route:
            route = route["speakers"]
        if isinstance(route, dict):
            if any(key in route for key in ("id", "output", "speaker_id", "languages")):
                speaker_configs = [route]
            else:
                speaker_configs = [{"id": name, **(config if isinstance(config, dict) else
                                                    {"languages": config})}
                                   for name, config in route.items()]
        elif isinstance(route, list):
            speaker_configs = [item if isinstance(item, dict) else {"id": item}
                               for item in route]
        else:
            speaker_configs = []
        if not speaker_configs:
            speaker_configs = [{"id": name, "languages": preferred_languages}
                               for name in self.outputs]
        results = []
        for speaker in speaker_configs:
            output_name = str(speaker.get(
                "output", speaker.get("speaker_id", speaker.get("id", ""))
            ))
            if output_name not in self.outputs:
                log.warning("announcement route references unknown output %s", output_name)
                continue
            langs = speaker.get("languages", preferred_languages)
            if isinstance(langs, str):
                langs = [langs]
            lang = next((item for item in langs if item in preferred_languages), None)
            if lang and lang in supported_languages():
                results.append((output_name, lang))
        return results

    def _play(self, output, announcement: Announcement):
        now = self.clock.now()
        if now > announcement.expires_ts:
            self._drop(announcement, "expired")
            return
        stages = dict(announcement.timings)
        beep = self.audio.generate_alert("high" if announcement.priority == 3 else "medium",
                                         publish=False)
        parts = [beep.samples, np.zeros(int(self.audio.sample_rate * 0.12), np.float32)]
        try:
            speech, rate = self.tts_router.synthesize(announcement.lang, announcement.text)
            if rate != self.audio.sample_rate:
                from app.services.audio_service import resample
                speech = resample(speech, rate, self.audio.sample_rate)
            parts.append(speech)
        except TTSUnavailable:
            with self._lock:
                self._counts["tts_fallbacks"] += 1
            log.warning("TTS unavailable; playing alert beeps only for %s", announcement.id)
        stages["audio_ready_ts"] = self.clock.now()
        samples = np.concatenate(parts).astype(np.float32, copy=False)
        clip = AudioClip(samples, self.audio.sample_rate, "announcement", {
            "announcement_id": announcement.id, "text": announcement.text,
            "lang": announcement.lang, "violation_id": announcement.violation_id,
        })
        log.info("announcement text [%s]: %s", announcement.lang, announcement.text)
        if self.clock.now() > announcement.expires_ts:
            self._drop(announcement, "expired")
            return
        stages["play_start_ts"] = self.clock.now()
        try:
            result = output.play(clip)
        except Exception as exc:
            log.exception("audio output %s failed", output.name)
            self._drop(announcement, f"output_error:{exc}")
            return
        stages["play_end_ts"] = result.ended_ts
        self._record_timings(announcement, stages)
        metadata = {**announcement.metadata(), "played_ts": result.started_ts,
                    "duration_s": clip.duration_s, "timings": stages,
                    "output": output.name, "clip_id": result.clip_id}
        self._publish(ANNOUNCE_PLAYED, metadata)
        with self._lock:
            self._pending = max(0, self._pending - 1)
            self._counts["played"] += 1
            self._log.append({**metadata, "status": "played"})

    def _record_timings(self, announcement, stages):
        points = {
            "violation_to_enriched_ms": (announcement.enriched_ts - announcement.violation_ts) * 1000,
            "enriched_to_text_ms": (stages["text_ready_ts"] - announcement.enriched_ts) * 1000,
            "text_to_audio_ms": (stages["audio_ready_ts"] - stages["text_ready_ts"]) * 1000,
            "violation_to_play_ms": (stages["play_start_ts"] - announcement.violation_ts) * 1000,
        }
        with self._lock:
            for name, value in points.items():
                self._stages[name].append(max(0.0, value))
                del self._stages[name][:-500]

    def _drop_payload(self, payload: dict, reason: str):
        data = {"announcement_id": uuid.uuid4().hex,
                "violation_id": payload.get("violation_id", payload.get("id")),
                "reason": reason, "dropped_ts": self.clock.now()}
        self._publish(ANNOUNCE_DROPPED, data)
        with self._lock:
            self._counts["dropped"] += 1
            self._log.append({**data, "status": "dropped"})

    def _queued(self, announcement: Announcement):
        self._publish(ANNOUNCE_QUEUED, announcement.metadata())
        with self._lock:
            self._pending += 1
            self._counts["queued"] += 1
            self._log.append({**announcement.metadata(), "status": "queued"})

    def _drop(self, announcement: Announcement, reason: str, queued: bool = True):
        data = {**announcement.metadata(), "reason": reason, "dropped_ts": self.clock.now()}
        self._publish(ANNOUNCE_DROPPED, data)
        with self._lock:
            if queued:
                self._pending = max(0, self._pending - 1)
            self._counts["dropped"] += 1
            self._log.append({**data, "status": "dropped"})

    def _publish(self, topic, payload):
        self.bus.publish(topic, payload, source="announcement")

    def log(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return list(self._log)[::-1][:max(0, limit)]

    def status(self) -> dict:
        with self._lock:
            timings = {}
            for name, samples in self._stages.items():
                sorted_samples = sorted(samples)
                if sorted_samples:
                    timings[name] = {
                        "p50": float(np.percentile(sorted_samples, 50)),
                        "p95": float(np.percentile(sorted_samples, 95)),
                    }
            return {
                "counts": dict(self._counts), "pending": self._pending,
                "queues": {name: len(item.heap) for name, item in self._queues.items()},
                "timings_ms": timings,
                "outputs": list(self.outputs),
            }
