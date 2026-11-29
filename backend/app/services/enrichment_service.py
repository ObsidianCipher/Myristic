"""Enrichment: the step between `violation.detected` and `violation.enriched`.

Until now nothing published `violation.enriched`, so no announcement ever played. This service
listens for each detected violation, looks at a few recent frames from the evidence buffer, reads
non-biometric attributes (body colour, rider apparel colour) and the registration plate, and publishes
`violation.enriched` for the announcement service, database logger and cloud outbox.

Safety rules:
  * A plate is `verified` only through vote_plate() (valid Indian format, frames agree, confident).
    Unverified plate text is never put on the bus, so it cannot leak to the dashboard or database.
  * Unknown colours are simply left out of the payload; the message composer then omits them.
  * Enrichment can never swallow a violation: on any failure a fallback event (everything unknown,
    plate unverified) is still published so the warning is still spoken, without a number.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import Counter, deque
from typing import Optional

import numpy as np

from app.events import VIOLATION_DETECTED, VIOLATION_ENRICHED
from app.vision.attributes import aggregate_colour, extract_attributes, frame_weights, sharpness
from app.vision.plates import PlateDecision, PlateReader, vote_plate

log = logging.getLogger("enrichment")


class EnrichmentService:
    def __init__(self, bus, evidence, clock, plate_reader: PlateReader, *, sample_frames: int = 3,
                 lookback_s: float = 1.0, colour_min_share: float = 0.45, plate_min_votes: int = 2,
                 plate_min_conf: float = 0.85, allow_corrections: bool = True):
        self.bus, self.evidence, self.clock, self.plate_reader = bus, evidence, clock, plate_reader
        self.sample_frames = max(1, int(sample_frames))
        self.lookback_s = max(0.0, float(lookback_s))
        self.colour_min_share = float(colour_min_share)
        self.plate_min_votes = max(1, int(plate_min_votes))
        self.plate_min_conf = float(plate_min_conf)
        self.allow_corrections = bool(allow_corrections)

        self._callback = self._on_detected
        self._running = False
        self._lock = threading.Lock()
        self._counts = Counter()
        self._reasons = Counter()
        self._latency_ms = deque(maxlen=500)

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self._running:
            return
        self.bus.subscribe(VIOLATION_DETECTED, self._callback, name="enrichment")
        self._running = True

    def stop(self) -> None:
        if not self._running:
            return
        self.bus.unsubscribe(self._callback)
        self._running = False

    def _on_detected(self, event) -> None:
        self.enrich(event.payload)

    # ------------------------------------------------------------ main entry
    def enrich(self, violation: dict) -> Optional[dict]:
        """Build and publish the enriched event for one violation payload. Returns what was published."""
        started = time.perf_counter()
        violation_id = str(violation.get("id") or violation.get("violation_id") or "")
        if not violation_id:
            log.error("ignoring violation without an id")
            return None
        try:
            attributes, decision, meta = self._analyse(violation)
        except Exception:
            log.exception("enrichment failed for %s; publishing fallback", violation_id)
            attributes, decision, meta = {}, PlateDecision("unverified", reason="error"), {"error": True}
            self._bump("errors")

        if decision.reason:
            meta["plate_reason"] = decision.reason  # also on the no-frames and error paths
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        payload = {
            "violation_id": violation_id,
            "status": "enriched",
            "attributes": dict(attributes),
            "plate": self._plate_payload(decision),
            "plate_status": decision.status,
            "enriched_ts": float(self.clock.now()),
            "enrichment": {**meta, "ms": round(elapsed_ms, 2), "plate_reader": self.plate_reader.name},
        }
        payload.update(attributes)  # flat body_colour / rider_colour, which the database logger reads
        if decision.confidence is not None:
            payload["plate_confidence"] = decision.confidence
        self.bus.publish(VIOLATION_ENRICHED, payload, source="enrichment")

        with self._lock:
            self._counts["enriched"] += 1
            self._counts["plate_" + decision.status] += 1
            if "body_colour" in attributes:
                self._counts["body_colour_known"] += 1
            if decision.status != "verified":
                self._reasons[decision.reason or "unknown"] += 1
            self._latency_ms.append(elapsed_ms)
        return payload

    # ------------------------------------------------------------ analysis
    def _analyse(self, violation: dict):
        ts = float(violation["ts"])
        bbox = [float(c) for c in violation["bbox"]]
        vehicle_class = str(violation.get("vehicle_class") or "other").lower()

        frames = self.evidence.frames_between(ts - self.lookback_s, ts + 0.001)
        samples = self._pick(frames)
        if not samples:
            self._bump("no_frames")
            return {}, PlateDecision("unverified", reason="no_frames"), {"frames": 0}

        body_names, body_shares, rider_names, rider_shares, reads, focus = [], [], [], [], [], []
        scene_reasons = []  # why a frame's colours were withheld (dark, colour_cast, ...), one per such frame
        for frame_ts, frame in samples:
            box = self._bbox_at(violation, bbox, frame_ts, ts)
            found = extract_attributes(frame, box, vehicle_class, self.colour_min_share)
            focus.append(sharpness(frame, box))
            if found.get("scene_reason"):
                scene_reasons.append(found["scene_reason"])
                self._bump("colour_withheld_" + found["scene_reason"])
            body_names.append(found.get("body_colour"))
            body_shares.append(found.get("body_share", 0.0))
            rider_names.append(found.get("rider_colour"))
            rider_shares.append(found.get("rider_share", 0.0))
            try:
                reads.append(self.plate_reader.read(frame, box, frame_ts))
            except Exception:
                log.exception("plate reader failed")
                reads.append(None)

        attributes = {}
        weights = frame_weights(focus)  # blurry frames get a lower vote than sharp ones
        body, body_share = aggregate_colour(body_names, body_shares, weights)
        if body:
            attributes["body_colour"] = body
        rider, rider_share = aggregate_colour(rider_names, rider_shares, weights)
        if rider:
            attributes["rider_colour"] = rider

        decision = vote_plate(reads, self.plate_min_votes, self.plate_min_conf, self.allow_corrections)
        meta = {"frames": len(samples), "plate_votes": decision.votes, "plate_corrected": decision.corrected,
                "colour_share": {"body": body_share, "rider": rider_share},
                "frame_weights": [round(w, 3) for w in weights], "scene_reasons": scene_reasons}
        return attributes, decision, meta

    def _pick(self, frames):
        n = len(frames)
        if n <= self.sample_frames:
            return list(frames)
        indexes = sorted({int(round(i)) for i in np.linspace(0, n - 1, self.sample_frames)})
        return [frames[i] for i in indexes]  # always includes the newest (the violation frame)

    @staticmethod
    def _bbox_at(violation: dict, final_bbox, frame_ts: float, violation_ts: float):
        """Where the vehicle was at an earlier frame: its trajectory footprint with the final box size."""
        trajectory = violation.get("trajectory") or []
        if abs(frame_ts - violation_ts) < 1e-3 or not trajectory:
            return final_bbox
        _, (fx, fy) = min(trajectory, key=lambda item: abs(float(item[0]) - frame_ts))
        w, h = final_bbox[2] - final_bbox[0], final_bbox[3] - final_bbox[1]
        return [fx - w / 2.0, fy - h, fx + w / 2.0, fy]

    @staticmethod
    def _plate_payload(decision: PlateDecision) -> dict:
        if decision.status == "verified":
            return {"status": "verified", "text": decision.text, "confidence": decision.confidence}
        out = {"status": "unverified", "reason": decision.reason}  # never the unverified text
        if decision.confidence is not None:
            out["confidence"] = decision.confidence
        return out

    # ------------------------------------------------------------ inspection
    def _bump(self, key: str) -> None:
        with self._lock:
            self._counts[key] += 1

    def status(self) -> dict:
        with self._lock:
            counts, reasons, latency = dict(self._counts), dict(self._reasons), list(self._latency_ms)
        return {
            "running": self._running,
            "plate_reader": self.plate_reader.name,
            "counts": counts,
            "plate_unverified_reasons": reasons,
            "latency_ms": ({"p50": round(float(np.percentile(latency, 50)), 2),
                            "p95": round(float(np.percentile(latency, 95)), 2)} if latency else None),
            "settings": {"sample_frames": self.sample_frames, "lookback_s": self.lookback_s,
                         "colour_min_share": self.colour_min_share, "plate_min_votes": self.plate_min_votes,
                         "plate_min_conf": self.plate_min_conf, "plate_corrections": self.allow_corrections},
        }
