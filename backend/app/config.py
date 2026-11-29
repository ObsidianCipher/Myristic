import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    # ---- camera
    # sim            -> synthetic test pattern (no hardware, always works)
    # webcam[:N]     -> local webcam, index N (default 0)
    # file:<path>    -> looping video file
    # rtsp://... or http://...  -> network stream
    camera_source: str = os.getenv("CAMERA_SOURCE", "sim")
    camera_width: int = int(os.getenv("CAMERA_WIDTH", "640"))
    camera_height: int = int(os.getenv("CAMERA_HEIGHT", "480"))
    camera_fps: int = int(os.getenv("CAMERA_FPS", "15"))
    jpeg_quality: int = int(os.getenv("JPEG_QUALITY", "80"))
    reconnect_delay_s: float = float(os.getenv("CAMERA_RECONNECT_DELAY", "2.0"))
    max_read_failures: int = int(os.getenv("CAMERA_MAX_READ_FAILURES", "30"))

    # ---- waveform
    signal_source: str = os.getenv("SIGNAL_SOURCE", "sim")
    waveform_buffer_s: float = float(os.getenv("WAVEFORM_BUFFER_S", "30"))
    waveform_chunk_ms: int = int(os.getenv("WAVEFORM_CHUNK_MS", "50"))

    # ---- audio (generated in memory, never saved to disk)
    audio_sample_rate: int = int(os.getenv("AUDIO_SAMPLE_RATE", "16000"))
    audio_max_seconds: float = float(os.getenv("AUDIO_MAX_SECONDS", "10"))
    audio_tts: str = os.getenv("AUDIO_TTS", "auto")  # auto | espeak | none

    # ---- clock (single time source for the backend)
    clock_timezone: str = os.getenv("CLOCK_TIMEZONE", "Asia/Kolkata")  # IANA name, e.g. Asia/Kolkata

    # ---- power
    power_source: str = os.getenv("POWER_SOURCE", "sim")
    power_sample_interval_s: float = float(os.getenv("POWER_SAMPLE_INTERVAL_S", "1.0"))
    power_history_size: int = int(os.getenv("POWER_HISTORY_SIZE", "3600"))
    power_max_out_w: float = float(os.getenv("POWER_MAX_OUT_W", "80"))
    power_min_voltage_v: float = float(os.getenv("POWER_MIN_VOLTAGE_V", "11.0"))
    power_max_current_a: float = float(os.getenv("POWER_MAX_CURRENT_A", "8.0"))

    # ---- traffic light
    light_source: str = os.getenv("LIGHT_SOURCE", "sim")
    light_sim_plan: str = os.getenv("LIGHT_SIM_PLAN", "green:20,yellow:3,red:25")
    light_video_roi: str = os.getenv("LIGHT_VIDEO_ROI", "[0.0, 0.0, 1.0, 1.0]")
    light_video_fps: float = float(os.getenv("LIGHT_VIDEO_FPS", "5"))
    light_video_min_conf: float = float(os.getenv("LIGHT_VIDEO_MIN_CONF", "0.6"))
    light_min_dwell_s: float = float(os.getenv("LIGHT_MIN_DWELL_S", "0.5"))
    light_smoothing_frames: int = int(os.getenv("LIGHT_SMOOTHING_FRAMES", "5"))
    # ---- event bus (in-process, RAM only)
    event_bus_history: int = int(os.getenv("EVENT_BUS_HISTORY", "500"))
    event_bus_queue_size: int = int(os.getenv("EVENT_BUS_QUEUE_SIZE", "1000"))

    # ---- per-camera zones
    zones_file: str = os.getenv("ZONES_FILE", "config/zones.json")
    zones_autosave: bool = os.getenv("ZONES_AUTOSAVE", "0").strip().lower() in ("1", "true", "yes", "on")

    # ---- detection and tracking
    detector_source: str = os.getenv("DETECTOR_SOURCE", "scenario")
    detector_class_map: str = os.getenv("DETECTOR_CLASS_MAP", "{}")
    vision_fps: float = float(os.getenv("VISION_FPS", "10"))
    track_min_hits: int = int(os.getenv("TRACK_MIN_HITS", "3"))
    track_max_age_s: float = float(os.getenv("TRACK_MAX_AGE_S", "1.5"))
    track_iou_match: float = float(os.getenv("TRACK_IOU_MATCH", "0.3"))
    detect_conf_high: float = float(os.getenv("DETECT_CONF_HIGH", "0.5"))
    detect_conf_low: float = float(os.getenv("DETECT_CONF_LOW", "0.1"))

    # ---- violations and evidence
    violation_red_grace_s: float = float(os.getenv("VIOLATION_RED_GRACE_S", "0.3"))
    violation_jitter_margin_norm: float = float(os.getenv("VIOLATION_JITTER_MARGIN_NORM", "0.01"))
    encroach_min_stop_s: float = float(os.getenv("ENCROACH_MIN_STOP_S", "2.0"))
    encroach_min_past_norm: float = float(os.getenv("ENCROACH_MIN_PAST_NORM", "0.01"))
    zebra_min_overlap: float = float(os.getenv("ZEBRA_MIN_OVERLAP", "0.3"))
    violation_history: int = int(os.getenv("VIOLATION_HISTORY", "500"))
    evidence_buffer_s: float = float(os.getenv("EVIDENCE_BUFFER_S", "8"))
    evidence_pre_s: float = float(os.getenv("EVIDENCE_PRE_S", "2"))
    evidence_post_s: float = float(os.getenv("EVIDENCE_POST_S", "2"))
    evidence_max_violations: int = int(os.getenv("EVIDENCE_MAX_VIOLATIONS", "50"))

    # enrichment: attributes + plate verification (publishes violation.enriched)
    enrich_enabled: bool = os.getenv("ENRICH_ENABLED", "1").strip().lower() in ("1", "true", "yes", "on")
    enrich_plate_reader: str = os.getenv("ENRICH_PLATE_READER", "auto")  # auto | none | scenario | tesseract
    enrich_frames: int = int(os.getenv("ENRICH_FRAMES", "3"))
    enrich_lookback_s: float = float(os.getenv("ENRICH_LOOKBACK_S", "1.0"))
    enrich_colour_min_share: float = float(os.getenv("ENRICH_COLOUR_MIN_SHARE", "0.45"))
    enrich_plate_min_votes: int = int(os.getenv("ENRICH_PLATE_MIN_VOTES", "2"))
    enrich_plate_min_conf: float = float(os.getenv("ENRICH_PLATE_MIN_CONF", "0.85"))
    enrich_plate_corrections: bool = os.getenv("ENRICH_PLATE_CORRECTIONS", "1").strip().lower() in ("1", "true", "yes", "on")
    evidence_max_mb: float = float(os.getenv("EVIDENCE_MAX_MB", "64"))

    # ---- durable violation, evidence, and announcement storage
    db_path: str = os.getenv("DB_PATH", "data/myristic.db")
    db_retention_days: int = int(os.getenv("DB_RETENTION_DAYS", "30"))
    db_evidence_max_mb: float = float(os.getenv("DB_EVIDENCE_MAX_MB", "512"))
    db_batch_ms: int = int(os.getenv("DB_BATCH_MS", "200"))

    # ---- public-warning announcements
    announce_langs: str = os.getenv("ANNOUNCE_LANGS", "en,hi,ta")
    announce_max_age_s: float = float(os.getenv("ANNOUNCE_MAX_AGE_S", "10"))
    announce_queue_max: int = int(os.getenv("ANNOUNCE_QUEUE_MAX", "20"))
    announce_routing: str = os.getenv("ANNOUNCE_ROUTING", "{}")
    tts_engines: str = os.getenv(
        "TTS_ENGINES", '{"en":["espeak","none"],"hi":["espeak","none"],"ta":["espeak","none"]}'
    )
    tts_cache_size: int = int(os.getenv("TTS_CACHE_SIZE", "64"))
    announce_clip_ttl_s: float = float(os.getenv("ANNOUNCE_CLIP_TTL_S", "60"))
    announce_clip_max: int = int(os.getenv("ANNOUNCE_CLIP_MAX", "100"))

    # ---- edge-to-cloud store-and-forward
    cloud_client: str = os.getenv("CLOUD_CLIENT", "loopback")
    # No built-in default: a key that ships in the source is a key everyone knows. Unset means the
    # /cloud API answers 503 (fail closed) and CLOUD_CLIENT=http:<url> refuses to start. The
    # in-process loopback client does not use it. Set a long random value (>= 16 characters).
    cloud_api_key: str = os.getenv("CLOUD_API_KEY", "")
    cloud_db_path: str = os.getenv("CLOUD_DB_PATH", "data/cloud.db")
    outbox_batch: int = int(os.getenv("OUTBOX_BATCH", "20"))
    outbox_max_backoff_s: float = float(os.getenv("OUTBOX_MAX_BACKOFF_S", "60"))
    heartbeat_s: float = float(os.getenv("HEARTBEAT_S", "10"))
    gateway_id: str = os.getenv("GATEWAY_ID", "gateway0")

    # ---- dashboard WebSocket
    ws_max_clients: int = int(os.getenv("WS_MAX_CLIENTS", "20"))
    # Empty token = local-only: only loopback clients may connect. Set WS_TOKEN to let remote
    # dashboards in (they pass it as ?token=...).
    ws_token: str = os.getenv("WS_TOKEN", "")
    vision_ws_hz: float = float(os.getenv("VISION_WS_HZ", "5"))
    ws_client_queue: int = int(os.getenv("WS_CLIENT_QUEUE", "200"))
    ws_heartbeat_s: float = float(os.getenv("WS_HEARTBEAT_S", "20"))
    ws_idle_timeout_s: float = float(os.getenv("WS_IDLE_TIMEOUT_S", "90"))


settings = Settings()
