"""Topic names published on the in-process event bus.

Each constant carries a comment naming the payload keys later steps will put
in Event.payload. Subscribers may match an exact topic, "prefix.*" or "*".
"""
from __future__ import annotations

# keys: light_id, state ("red"|"yellow"|"green"|"unknown"), previous, confidence, ts
LIGHT_STATE_CHANGED = "light.state_changed"
# keys: violation_id, type, track_id, camera_id, frame_id, evidence
VIOLATION_DETECTED = "violation.detected"
# keys: violation_id, attributes (colour, class...), plate, plate_confidence
VIOLATION_ENRICHED = "violation.enriched"
# keys: announcement_id, violation_id, language, text
ANNOUNCE_QUEUED = "announce.queued"
# keys: announcement_id, violation_id, language, duration_s
ANNOUNCE_PLAYED = "announce.played"
# keys: announcement_id, violation_id, reason ("queue_full"|"stale"|"tts_failed")
ANNOUNCE_DROPPED = "announce.dropped"
# keys: the PowerService alert as a dict (source-defined fields)
SYSTEM_POWER_ALERT = "system.power_alert"
# keys: uptime_s, services (name -> status summary)
SYSTEM_HEARTBEAT = "system.heartbeat"
# keys: batch_size, ok, error, pending
CLOUD_SYNC = "cloud.sync"

ALL_TOPICS = (
    LIGHT_STATE_CHANGED, VIOLATION_DETECTED, VIOLATION_ENRICHED,
    ANNOUNCE_QUEUED, ANNOUNCE_PLAYED, ANNOUNCE_DROPPED,
    SYSTEM_POWER_ALERT, SYSTEM_HEARTBEAT, CLOUD_SYNC,
)
