"""Violation engine definitions:

- red_light_jump: a track's footprint crosses the stop line in the approach direction while
  the light state at the crossing frame timestamp is red and red_elapsed_s is beyond grace.
  Yellow/green and vehicles already downstream when red began do not count.
- stop_line_encroachment: during red, a stationary track has footprint past the line but remains
  inside a junction zone, meaning it stopped over the line instead of completing a run-through.
- zebra_encroachment: during red, a stationary track's bbox overlaps a zebra zone beyond threshold.
Unknown light states are suppressed. Exactly one violation is emitted per track/type/red phase.
Only CONFIRMED tracks are evaluated: a tentative track may be a false detection, and a lost track's
position is only the tracker's prediction, so neither is good enough evidence for a fine.

Per-track memory (_dedup, _side_history) is pruned as tracks leave the tracker's live set, so it is
bounded by the number of live tracks, not by uptime. The tracker never reuses an id, so a pruned key
can never be needed again. Evaluation runs on the single vision worker thread.
"""
from __future__ import annotations

import collections
import logging
import math
import threading
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

from app.events import VIOLATION_DETECTED
from app.geometry import bbox_polygon_overlap, signed_distance_to_line, to_pixels

log = logging.getLogger("violations")

_LATENCY_WINDOW = 1000   # detection latencies kept for the p50/p95 in status()


@dataclass(frozen=True)
class Violation:
    id: str
    type: str
    camera_id: str
    track_id: int
    ts: float
    detected_ts: float
    vehicle_class: str
    bbox: tuple[float, float, float, float]
    trajectory: tuple
    light_context: dict
    zone_ids: tuple[str, ...]
    score: float
    status: str = "pending_enrichment"

    def to_payload(self) -> dict:
        return {
            "id": self.id, "type": self.type, "camera_id": self.camera_id,
            "track_id": self.track_id, "ts": self.ts, "detected_ts": self.detected_ts,
            "vehicle_class": self.vehicle_class, "bbox": list(self.bbox),
            "trajectory": [list(item) for item in self.trajectory],
            "light_context": dict(self.light_context), "zone_ids": list(self.zone_ids),
            "score": self.score, "status": self.status,
        }


class ViolationService:
    def __init__(self, vision, light, zones, clock, bus, evidence,
                 red_grace_s: float = 0.3, jitter_margin_norm: float = 0.01,
                 encroach_min_stop_s: float = 2.0, encroach_min_past_norm: float = 0.01,
                 zebra_min_overlap: float = 0.3, history_size: int = 500,
                 camera_id: str = "cam0"):
        self.vision = vision
        self.light = light
        self.zones = zones
        self.clock = clock
        self.bus = bus
        self.evidence = evidence
        self.red_grace_s = float(red_grace_s)
        self.jitter_margin_norm = float(jitter_margin_norm)
        self.encroach_min_stop_s = float(encroach_min_stop_s)
        self.encroach_min_past_norm = float(encroach_min_past_norm)
        self.zebra_min_overlap = float(zebra_min_overlap)
        self.history_size = max(1, int(history_size))
        self.camera_id = camera_id
        self._history = []
        self._counts = {"red_light_jump": 0, "stop_line_encroachment": 0,
                        "zebra_encroachment": 0}
        self._suppressed_unknown = 0
        self._skipped_unconfirmed = 0
        self._dedup = set()           # (track_id, type, zone_id, red_phase)
        self._side_history = {}       # (track_id, stop_id) -> last side of the line
        self._latencies = collections.deque(maxlen=_LATENCY_WINDOW)
        self._lock = threading.Lock()
        self._subscribers = []
        self._sub_lock = threading.Lock()
        self._counter = 0
        self._callback = self._on_vision
        vision.subscribe(self._callback)

    def start(self):
        # Vision and evidence are subscribed in __init__; this keeps service lifecycle consistent.
        return None

    def stop(self):
        self.vision.unsubscribe(self._callback)

    def subscribe(self, callback: Callable[[Violation], None]):
        with self._sub_lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback):
        with self._sub_lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    def _on_vision(self, frame_ts: float, frame_id: int, frame, tracks):
        # The tracker's snapshot is its full live set and ids are never reused, so an id that is
        # absent has been removed for good. Prune before the unknown-light early return so memory
        # is released even while the light is unreadable.
        self.prune({t.id for t in tracks})
        if hasattr(self.evidence, "push"):
            self.evidence.push(frame_ts, frame)
        state = self.light.state_at(frame_ts)
        if state == "unknown":
            with self._lock:
                self._suppressed_unknown += 1
            return

        for track in tracks:
            self._evaluate_track(track, frame_ts, frame_id)

    def evaluate(self, frame_ts: float, tracks: list) -> list[Violation]:
        """Direct synchronous evaluation for tests and exact frame-time semantics."""
        state = self.light.state_at(frame_ts)
        if state == "unknown":
            with self._lock:
                self._suppressed_unknown += 1
            return []
        violations = []
        for track in tracks:
            got = self._evaluate_track(track, frame_ts, 0)
            if got:
                violations.extend(got)
        return violations

    def _scene(self):
        try:
            return self.zones.get_scene(self.camera_id)
        except KeyError:
            return None

    def _trajectory_points(self, track):
        points = []
        for item in getattr(track, "trajectory", ()):
            if len(item) >= 3:
                if isinstance(item[1], (tuple, list, np.ndarray)):
                    points.append((float(item[0]), tuple(map(float, item[1]))))
                else:
                    points.append((float(item[0]), (float(item[1]), float(item[2]))))
        return points

    def prune(self, live_track_ids) -> int:
        """Forget per-track state for every track id not in live_track_ids. Returns entries dropped."""
        live = set(live_track_ids)
        dead_dedup = [k for k in self._dedup if k[0] not in live]
        dead_sides = [k for k in self._side_history if k[0] not in live]
        self._dedup.difference_update(dead_dedup)
        for k in dead_sides:
            del self._side_history[k]
        return len(dead_dedup) + len(dead_sides)

    def _stationary(self, track, frame_ts: float) -> bool:
        """True if the track has been (nearly) still for the LAST encroach_min_stop_s seconds.

        Only that trailing window counts: a vehicle that drove for ten seconds and stopped two
        seconds ago is stationary; averaging the whole trajectory would call it moving. There must
        be a sample at or before the start of the window, so a track that has only just appeared is
        never reported as having been stationary for the full duration.
        """
        points = [p for p in self._trajectory_points(track) if p[0] <= frame_ts]
        if len(points) < 2:
            return False
        end_ts, end_pt = points[-1]
        cutoff = end_ts - self.encroach_min_stop_s
        anchor = None
        for ts, pt in points:          # the newest sample at or before the cutoff
            if ts <= cutoff + 1e-9:
                anchor = (ts, pt)
            else:
                break
        if anchor is None:
            return False
        duration = max(end_ts - anchor[0], 1e-9)
        dx = end_pt[0] - anchor[1][0]
        dy = end_pt[1] - anchor[1][1]
        return math.hypot(dx, dy) / duration <= 8.0

    @staticmethod
    def _line_normal(a, b, approach):
        """Unit normal of line a-b pointing in the approach direction, or None for a degenerate line."""
        line_dir = b - a
        line_len = float(np.linalg.norm(line_dir))
        if line_len <= 0:
            return None
        n = np.array([-line_dir[1], line_dir[0]]) / line_len
        if float(n @ approach) < 0:
            n = -n
        return n

    def _evaluate_track(self, track, frame_ts: float, frame_id: int) -> list[Violation]:
        if getattr(track, "state", "confirmed") != "confirmed":
            with self._lock:
                self._skipped_unconfirmed += 1
            return []
        scene = self._scene()
        if scene is None:
            return []
        state = self.light.state_at(frame_ts)
        if state == "unknown":
            with self._lock:
                self._suppressed_unknown += 1
            return []

        red_elapsed = self.light.red_elapsed_s(frame_ts)
        red_phase = None
        if state == "red" and red_elapsed is not None:
            red_phase = round(frame_ts-red_elapsed, 6)

        footprint = np.asarray(track.footprint, dtype=np.float64)
        stop_zones = [z for z in scene.zones if z.kind == "stop_line"]
        found = []
        for stop in stop_zones:
            if state == "red" and red_elapsed is not None and red_elapsed >= self.red_grace_s:
                a = to_pixels(stop.points[0], scene.frame_size)
                b = to_pixels(stop.points[1], scene.frame_size)
                p = footprint
                n = self._line_normal(a, b, np.asarray(stop.approach, dtype=np.float64))
                if n is None:
                    continue
                margin_px = self.jitter_margin_norm * max(scene.frame_size)
                d = float((p-a) @ n)

                side = 1 if d > margin_px else (-1 if d < -margin_px else 0)
                previous_side = self._side_history.get((track.id, stop.id))
                if previous_side is None:
                    trajectory_points = self._trajectory_points(track)
                    if len(trajectory_points) >= 2:
                        prior = np.asarray(trajectory_points[-2][1], dtype=np.float64)
                        prior_d = float((prior-a) @ n)
                        previous_side = 1 if prior_d > margin_px else (-1 if prior_d < -margin_px else 0)
                    else:
                        previous_side = side
                if side != 0:
                    self._side_history[(track.id, stop.id)] = side

                crossed = previous_side == -1 and side == 1
                if crossed:
                    red_onset = red_phase
                    already_past = False
                    if red_onset is not None:
                        for item in reversed(self._trajectory_points(track)):
                            ts, pt = item
                            if ts <= red_onset:
                                dist = float((np.asarray(pt)-a) @ n)
                                already_past = dist > margin_px
                                break
                    key = (track.id, "red_light_jump", stop.id, red_phase)
                    if not already_past and key not in self._dedup:
                        self._dedup.add(key)
                        found.append(self._raise(track, frame_ts, "red_light_jump",
                                                 [stop.id], scene, frame_id))

        if state == "red":
            is_stationary = self._stationary(track, frame_ts)
            if is_stationary:
                for stop in stop_zones:
                    a = to_pixels(stop.points[0], scene.frame_size)
                    b = to_pixels(stop.points[1], scene.frame_size)
                    p = footprint
                    n = self._line_normal(a, b, np.asarray(stop.approach, dtype=np.float64))
                    if n is None:
                        continue
                    dist_norm = float((p-a) @ n)/max(scene.frame_size)
                    if dist_norm > self.encroach_min_past_norm:
                        inside_junction = any(z.kind == "junction" and
                                              self._point_in_scene_zone(footprint, z, scene)
                                              for z in scene.zones)
                        if inside_junction:
                            key=(track.id,"stop_line_encroachment",stop.id,red_phase)
                            if key not in self._dedup:
                                self._dedup.add(key)
                                found.append(self._raise(track, frame_ts,
                                                         "stop_line_encroachment", [stop.id], scene, frame_id))

                bbox = np.asarray(track.bbox, dtype=np.float64)
                for zebra in [z for z in scene.zones if z.kind == "zebra"]:
                    polygon = np.array([to_pixels(pt, scene.frame_size) for pt in zebra.points])
                    overlap=bbox_polygon_overlap(bbox,polygon)
                    if overlap >= self.zebra_min_overlap:
                        key=(track.id,"zebra_encroachment",zebra.id,red_phase)
                        if key not in self._dedup:
                            self._dedup.add(key)
                            found.append(self._raise(track, frame_ts,
                                                     "zebra_encroachment", [zebra.id], scene, frame_id))
        return found

    def _point_in_scene_zone(self, point, zone, scene):
        from app.geometry import point_in_polygon
        p=np.asarray(point,dtype=np.float64)
        poly=np.array([to_pixels(q,scene.frame_size) for q in zone.points])
        return point_in_polygon(p,poly)

    def _raise(self, track, frame_ts, violation_type, zone_ids, scene, frame_id):
        state=self.light.state_at(frame_ts)
        elapsed=self.light.red_elapsed_s(frame_ts)
        bbox=tuple(map(float,track.bbox))
        points=[]
        for item in getattr(track,"trajectory",())[-20:]:
            if isinstance(item[1],(tuple,list,np.ndarray)):
                points.append([float(item[0]), list(map(float,item[1]))])
            else:
                points.append([float(item[0]), [float(item[1]),float(item[2])]])
        age=getattr(track,"age_s",0.0)
        hits=getattr(track,"hits",1)
        stability=1.0/(1.0+abs(float(elapsed or 0.0))*0.1)
        score=float(min(1.0,0.3+0.02*hits+0.01*age+0.2*stability))
        with self._lock:
            self._counter+=1
            violation_id=f"V{self._counter:08d}"
            violation=Violation(violation_id,violation_type,self.camera_id,int(track.id),
                                float(frame_ts),float(self.clock.now()),str(track.cls),bbox,
                                tuple(tuple(x) for x in points),
                                {"state":state,"red_elapsed_s":elapsed},
                                tuple(zone_ids),score,"pending_enrichment")
            if len(self._history)>=self.history_size:
                self._history.pop(0)
            self._history.append(violation)
            self._counts[violation_type]+=1
            self._latencies.append(max(0.0,violation.detected_ts-violation.ts))
        payload=violation.to_payload()
        payload["evidence"]={"captured":False}
        self.bus.publish(VIOLATION_DETECTED,payload,source="violation")
        try:
            evidence=self.evidence.capture(violation)
            payload["evidence"]={"evidence_id":evidence.violation_id,"captured":evidence.complete}
        except Exception:
            log.exception("could not capture violation evidence")
        with self._sub_lock:
            subscribers=list(self._subscribers)
        for cb in subscribers:
            try:
                cb(violation)
            except Exception:
                log.exception("violation subscriber failed")
        log.info("violation %s track=%s type=%s ts=%.3f",violation.id,violation.track_id,
                 violation.type,violation.ts)
        return violation

    def recent(self, limit=50, violation_type=None, since=None):
        with self._lock:
            items=list(self._history)
        if violation_type:
            items=[v for v in items if v.type==violation_type]
        if since is not None:
            items=[v for v in items if v.ts>=float(since)]
        return list(reversed(items))[:max(0,min(limit,500))]

    def get(self, violation_id):
        with self._lock:
            for violation in reversed(self._history):
                if violation.id==violation_id:
                    return violation
        return None

    def status(self):
        with self._lock:
            counts=dict(self._counts)
            suppressed=self._suppressed_unknown
            latencies=sorted(self._latencies)
            if latencies:
                p50=float(np.percentile(latencies,50))
                p95=float(np.percentile(latencies,95))
            else:
                p50=p95=None
            return {"history":len(self._history),"counts":counts,
                    "suppressed_unknown":suppressed,
                    "skipped_unconfirmed":self._skipped_unconfirmed,
                    "tracked_state":{"dedup":len(self._dedup),"side_history":len(self._side_history)},
                    "detection_latency_s":{"p50":p50,"p95":p95},
                    "detection_latency_ms":{"p50":None if p50 is None else p50*1000.0,
                                            "p95":None if p95 is None else p95*1000.0}}
