import json
from functools import lru_cache

from app.config import settings
from app.services.audio_service import AudioService, EspeakTTS
from app.services.camera_service import CameraService
from app.services.clock_service import ClockService
from app.services.event_bus import EventBus
from app.services.light_service import LightService
from app.services.power_service import PowerService, PowerThresholds
from app.services.waveform_service import WaveformService
from app.services.zone_service import ZoneService
from app.services.enrichment_service import EnrichmentService
from app.services.evidence import EvidenceBuffer
from app.services.violation_service import ViolationService
from app.services.vision_service import VisionService
from app.vision.plates import NullPlateReader, OCRPlateReader, ScenarioPlateReader, tesseract_ocr_fn
from app.vision.tracker import ByteTracker
from app.sources import (build_camera_source, build_detector_source, build_light_source,
                         build_power_source, build_signal_source)
from app.db.sqlite import SQLiteViolationRepository, init_database
from app.services.db_logger import DbLogger
from app.db.cloud_store import CloudStore
from app.db.sqlite import SQLiteOutboxRepository
from app.services.outbox_service import (
    HeartbeatService,
    HttpCloudClient,
    LoopbackCloudClient,
    OutboxService,
    OutboxWriter,
)
from app.services.tts_router import TTSRouter
from app.services.announcement_service import AnnouncementService
from app.sources.audio_outputs import BrowserOutput
from app.services.ws_hub import WebSocketHub


@lru_cache
def get_sqlite_database():
    return init_database(settings.db_path)


@lru_cache
def get_violation_repository():
    return SQLiteViolationRepository()


@lru_cache
def get_db_logger():
    return DbLogger(get_event_bus(), get_sqlite_database(), get_violation_repository(),
                    get_evidence_store(), get_clock_service(),
                    batch_ms=settings.db_batch_ms,
                    retention_days=settings.db_retention_days,
                    evidence_max_mb=settings.db_evidence_max_mb)


@lru_cache
def get_outbox_repository():
    return SQLiteOutboxRepository()


@lru_cache
def get_cloud_store():
    store = CloudStore(settings.cloud_db_path)
    store.migrate()
    return store


@lru_cache
def get_loopback_cloud_client():
    if settings.cloud_client == "loopback":
        return LoopbackCloudClient(get_cloud_store(), get_clock_service())
    return None


@lru_cache
def get_cloud_client():
    if settings.cloud_client == "loopback":
        return get_loopback_cloud_client()
    if settings.cloud_client.startswith("http:"):
        url = settings.cloud_client[len("http:"):]
        if not url.startswith(("http://", "https://")):
            raise ValueError("CLOUD_CLIENT must be 'loopback' or 'http:<url>'")
        if not settings.cloud_api_key:
            raise ValueError("CLOUD_API_KEY must be set when CLOUD_CLIENT is http:<url>")
        return HttpCloudClient(url, settings.cloud_api_key)
    raise ValueError("CLOUD_CLIENT must be 'loopback' or 'http:<url>'")


@lru_cache
def get_outbox_writer():
    return OutboxWriter(get_event_bus(), get_sqlite_database(),
                        get_outbox_repository(), get_clock_service(),
                        gateway_id=settings.gateway_id)


@lru_cache
def get_outbox_service():
    return OutboxService(
        get_sqlite_database(), get_outbox_repository(), get_cloud_client(),
        get_clock_service(), get_event_bus(), batch_size=settings.outbox_batch,
        max_backoff_s=settings.outbox_max_backoff_s,
    )


@lru_cache
def get_heartbeat_service():
    return HeartbeatService(
        get_event_bus(), get_clock_service(), get_camera_service(), get_vision_service(),
        get_power_service(), get_outbox_writer(), get_outbox_service(),
        settings.heartbeat_s, settings.gateway_id,
    )


@lru_cache
def get_browser_output():
    return BrowserOutput(get_clock_service(), settings.announce_clip_ttl_s,
                         settings.announce_clip_max)


@lru_cache
def get_tts_router():
    try:
        chains = json.loads(settings.tts_engines)
    except json.JSONDecodeError as exc:
        raise ValueError("TTS_ENGINES must be valid JSON") from exc
    if not isinstance(chains, dict):
        raise ValueError("TTS_ENGINES must be a JSON object")
    return TTSRouter(chains, settings.audio_sample_rate, settings.tts_cache_size)


@lru_cache
def get_announcement_service():
    try:
        routing = json.loads(settings.announce_routing)
    except json.JSONDecodeError as exc:
        raise ValueError("ANNOUNCE_ROUTING must be valid JSON") from exc
    if not isinstance(routing, dict):
        raise ValueError("ANNOUNCE_ROUTING must be a JSON object")
    languages = tuple(lang.strip() for lang in settings.announce_langs.split(",") if lang.strip())
    browser = get_browser_output()
    outputs = {"browser": browser}

    def add_speaker(speaker):
        if isinstance(speaker, str):
            outputs.setdefault(speaker, browser)
        elif isinstance(speaker, dict):
            name = speaker.get("output", speaker.get("speaker_id", speaker.get("id")))
            if name:
                outputs.setdefault(str(name), browser)

    for route in routing.values():
        if isinstance(route, dict):
            route_speakers = route.get("speakers")
            if route_speakers is None:
                if any(key in route for key in ("id", "output", "languages")):
                    add_speaker(route)
                    continue
                route_speakers = route
            if isinstance(route_speakers, dict):
                for name, config in route_speakers.items():
                    if name in outputs or isinstance(config, (dict, list, str)):
                        add_speaker({"id": name, **(config if isinstance(config, dict) else {})})
            elif isinstance(route_speakers, list):
                for speaker in route_speakers:
                    add_speaker(speaker)
        elif isinstance(route, list):
            for speaker in route:
                add_speaker(speaker)
    return AnnouncementService(
        get_event_bus(), get_audio_service(), get_tts_router(),
        outputs, get_zone_service(), get_clock_service(),
        routing=routing, languages=languages,
        max_age_s=settings.announce_max_age_s, queue_max=settings.announce_queue_max,
    )


# NOTE: camera_service now takes the clock; waveform_service and audio_service still stamp data with time.time() /
# time.monotonic() directly. They could take get_clock_service() here and call clock.now() instead,
# so every timestamp in the backend shares one source (and tests can fake it). Not done yet on purpose.


@lru_cache
def get_clock_service() -> ClockService:
    return ClockService(timezone=settings.clock_timezone)


@lru_cache
def get_event_bus() -> EventBus:
    return EventBus(
        get_clock_service(),
        history_size=settings.event_bus_history,
        queue_size=settings.event_bus_queue_size,
    )


@lru_cache
def get_camera_service() -> CameraService:
    clock = get_clock_service()
    light_state_fn = (lambda ts: "unknown") if settings.camera_source.startswith("scenario") else None
    source = build_camera_source(settings.camera_source, settings.camera_width,
                                 settings.camera_height, clock=clock,
                                 light_state_fn=light_state_fn)
    return CameraService(
        source,
        fps=settings.camera_fps,
        jpeg_quality=settings.jpeg_quality,
        reconnect_delay=settings.reconnect_delay_s,
        max_read_failures=settings.max_read_failures,
        clock=get_clock_service(),
    )


@lru_cache
def get_waveform_service() -> WaveformService:
    return WaveformService(
        build_signal_source(settings.signal_source),
        buffer_seconds=settings.waveform_buffer_s,
        chunk_ms=settings.waveform_chunk_ms,
    )


@lru_cache
def get_audio_service() -> AudioService:
    tts = None if settings.audio_tts == "none" else EspeakTTS()
    return AudioService(
        waveform=get_waveform_service(),
        tts=tts,
        sample_rate=settings.audio_sample_rate,
        max_seconds=settings.audio_max_seconds,
    )


@lru_cache
def get_power_service() -> PowerService:
    return PowerService(
        build_power_source(settings.power_source),
        get_clock_service(),
        sample_interval_s=settings.power_sample_interval_s,
        history_size=settings.power_history_size,
        thresholds=PowerThresholds(
            max_power_out_w=settings.power_max_out_w,
            min_voltage_v=settings.power_min_voltage_v,
            max_current_a=settings.power_max_current_a,
        ),
    )


@lru_cache
def get_light_service() -> LightService:
    clock = get_clock_service()
    source = build_light_source(
        settings.light_source,
        clock,
        settings.light_sim_plan,
        settings.light_video_roi,
        settings.light_video_min_conf,
    )
    light = LightService(
        source,
        clock,
        get_event_bus(),
        camera=get_camera_service() if source.needs_frames else None,
        smoothing_frames=settings.light_smoothing_frames if source.needs_frames else 1,
        min_dwell_s=settings.light_min_dwell_s if source.needs_frames else 0.0,
        video_fps=settings.light_video_fps,
    )
    camera = get_camera_service()
    scenario = getattr(camera, "scenario", None)
    if scenario is not None:
        scenario.light_state_fn = lambda ts: light.state_at(ts)   # the lamp drawn in the frame
        cycle = getattr(source, "cycle_s", None)
        if cycle:   # lock the generated traffic to the signal plan (red runners on red, others on green)
            scenario.align_to_light(source.state_at, cycle)
    return light


@lru_cache
def get_detector_source():
    try:
        class_map = json.loads(settings.detector_class_map)
        if not isinstance(class_map, dict):
            raise ValueError("DETECTOR_CLASS_MAP must be a JSON object")
    except json.JSONDecodeError as exc:
        raise ValueError("DETECTOR_CLASS_MAP must be valid JSON") from exc
    camera = get_camera_service()
    scenario = getattr(camera, "scenario", None)
    if scenario is None and settings.detector_source == "scenario":
        from app.sources.scenario import IntersectionScenario
        scenario = IntersectionScenario(get_clock_service(), seed=1)
    return build_detector_source(settings.detector_source, class_map,
                                 scenario=scenario, clock=get_clock_service())


@lru_cache
def get_tracker() -> ByteTracker:
    return ByteTracker(min_hits=settings.track_min_hits,
                       max_age_s=settings.track_max_age_s,
                       iou_threshold=settings.track_iou_match,
                       high_conf=settings.detect_conf_high,
                       low_conf=settings.detect_conf_low)


@lru_cache
def get_vision_service() -> VisionService:
    return VisionService(get_camera_service(), get_detector_source(), get_tracker(),
                         get_clock_service(), fps=settings.vision_fps)


@lru_cache
def get_ws_hub() -> WebSocketHub:
    return WebSocketHub(
        get_event_bus(), get_vision_service(), get_clock_service(),
        token=settings.ws_token, max_clients=settings.ws_max_clients,
        queue_size=settings.ws_client_queue, vision_hz=settings.vision_ws_hz,
        heartbeat_s=settings.ws_heartbeat_s, idle_timeout_s=settings.ws_idle_timeout_s,
        frame_width=settings.camera_width, frame_height=settings.camera_height,
    )


@lru_cache
def get_evidence_buffer() -> EvidenceBuffer:
    return EvidenceBuffer(buffer_s=settings.evidence_buffer_s,
                          pre_s=settings.evidence_pre_s,
                          post_s=settings.evidence_post_s,
                          max_mb=settings.evidence_max_mb,
                          max_violations=settings.evidence_max_violations)


@lru_cache
def get_evidence_store():
    return get_evidence_buffer().store


@lru_cache
def get_violation_service() -> ViolationService:
    return ViolationService(get_vision_service(), get_light_service(), get_zone_service(),
                            get_clock_service(), get_event_bus(), get_evidence_buffer(),
                            red_grace_s=settings.violation_red_grace_s,
                            jitter_margin_norm=settings.violation_jitter_margin_norm,
                            encroach_min_stop_s=settings.encroach_min_stop_s,
                            encroach_min_past_norm=settings.encroach_min_past_norm,
                            zebra_min_overlap=settings.zebra_min_overlap,
                            history_size=settings.violation_history,
                            camera_id="cam0")


@lru_cache
def get_zone_service() -> ZoneService:
    return ZoneService(
        camera_service=get_camera_service(),
        path=settings.zones_file,
        autosave=settings.zones_autosave,
    )


@lru_cache
def get_plate_reader():
    spec = settings.enrich_plate_reader.strip().lower()
    scenario = getattr(get_camera_service(), "scenario", None)
    if spec == "auto":  # demo footage has ground truth; real feeds default to "no plate reading"
        spec = "scenario" if scenario is not None else "none"
    if spec == "none":
        return NullPlateReader()
    if spec == "scenario":
        if scenario is None:
            raise ValueError("ENRICH_PLATE_READER=scenario needs CAMERA_SOURCE=scenario")
        return ScenarioPlateReader(scenario)
    if spec == "tesseract":  # raises RuntimeError if tesseract is missing: fail loudly, not silently
        return OCRPlateReader(tesseract_ocr_fn(), name="tesseract")
    raise ValueError(f"Unknown ENRICH_PLATE_READER '{spec}'. Use auto | none | scenario | tesseract")


@lru_cache
def get_enrichment_service() -> EnrichmentService:
    return EnrichmentService(
        get_event_bus(), get_evidence_buffer(), get_clock_service(), get_plate_reader(),
        sample_frames=settings.enrich_frames, lookback_s=settings.enrich_lookback_s,
        colour_min_share=settings.enrich_colour_min_share, plate_min_votes=settings.enrich_plate_min_votes,
        plate_min_conf=settings.enrich_plate_min_conf, allow_corrections=settings.enrich_plate_corrections,
    )
