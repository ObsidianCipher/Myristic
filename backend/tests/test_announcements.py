import random
import threading
import time

import numpy as np
import pytest

from app.nlg.text import render_warning, spell_plate
from app.services.announcement_service import AnnouncementService
from app.services.audio_service import AudioClip, AudioService, TTSUnavailable
from app.services.event_bus import EventBus
from app.services.tts_router import CommandTTS, TTSRouter
from app.sources.audio_outputs import BrowserOutput, FakeOutput


class Clock:
    def __init__(self, value=100.0):
        self.value = value

    def now(self):
        return self.value

    def epoch_ms(self):
        return int(self.value * 1000)


class Zones:
    def get_scene(self, _camera_id):
        raise KeyError("cam0")


class SpeechEngine:
    name = "neural"
    available = True

    def __init__(self, fail=False, delay=0):
        self.fail = fail
        self.delay = delay
        self.calls = []

    def synthesize(self, text, voice, speed):
        self.calls.append((text, voice, speed))
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("synthesis failed")
        return np.ones(800, dtype=np.float32) * 0.1, 8000


def violation(vid, kind="red_light_jump", **extra):
    return {
        "id": vid,
        "violation_id": vid,
        "type": kind,
        "camera_id": "cam0",
        "track_id": 1,
        "vehicle_class": "motorcycle",
        "body_colour": "red",
        "rider_colour": "blue",
        "plate_status": "unverified",
        "plate_text": "SECRET42",
        "ts": 90.0,
        **extra,
    }


def test_nlg_golden_english_hindi_plate_and_plate_statuses():
    en = render_warning({**violation("1"), "plate_status": "verified",
                         "plate_text": "AB12"}, "en")
    assert en == ("Attention, red two-wheeler, rider in blue. You crossed the red light."
                  " Registration: ay, bee, one, two.")
    hi = render_warning({**violation("2"), "plate_status": "verified",
                         "plate_text": "AB12"}, "hi")
    assert hi == ("ध्यान दें, लाल दोपहिया वाहन, चालक ने नीला पहना है। आपने लाल बत्ती पार की है।"
                  " नंबर: ए, बी, एक, दो.")
    for status in ("unverified", "not_visible", "timeout"):
        for lang in ("en", "hi"):
            text = render_warning({**violation(status), "plate_status": status}, lang)
            assert "SECRET42" not in text
            assert "Registration:" not in text
            assert "नंबर:" not in text
    expected = {
        "red_light_jump": ("You crossed the red light.", "आपने लाल बत्ती पार की है।"),
        "stop_line_encroachment": ("You stopped beyond the stop line.",
                                   "आपने स्टॉप लाइन के आगे रुका है।"),
        "zebra_encroachment": ("You are blocking the zebra crossing.",
                               "आपने ज़ेब्रा क्रॉसिंग को रोक रहा है।"),
    }
    for violation_type, (english, hindi) in expected.items():
        assert render_warning(violation(violation_type, violation_type), "en").endswith(english)
        assert render_warning(violation(violation_type, violation_type), "hi").endswith(hindi)


def test_plate_spelling_and_nonverified_plate_never_leaks():
    assert spell_plate("KA01AB1234", "en") == (
        "kay, ay, zero, one, ay, bee, one, two, three, four"
    )
    assert spell_plate("AB09", "hi") == "ए, बी, शून्य, नौ"
    before = spell_plate.cache_info().hits
    spell_plate("AB09", "hi")
    assert spell_plate.cache_info().hits > before
    rng = random.Random(12)
    statuses = ["unverified", "not_visible", "timeout", "uncertain", "missing"]
    for _ in range(100):
        plate = "".join(rng.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") for _ in range(8))
        status = rng.choice(statuses)
        text = render_warning({**violation("property"), "plate_text": plate,
                               "plate_status": status}, "en")
        assert plate not in text
        nested = render_warning({**violation("nested"), "plate": {
            "status": status, "text": plate
        }}, "hi")
        assert plate not in nested


def test_nlg_shortening_drops_zone_then_colours_and_obeys_audio_limit():
    payload = {
        **violation("long"),
        "plate_status": "verified",
        "plate_text": "KA01AB1234",
        "zone": "Very long named market junction and pedestrian crossing",
    }
    text = render_warning(payload, "en", max_chars=90)
    assert len(text) <= 90
    assert "Very long named" not in text
    assert "red two-wheeler" not in text


def test_tts_router_falls_through_engine_chain_and_cache():
    bad, good = SpeechEngine(fail=True), SpeechEngine()
    router = TTSRouter({"en": [bad, good]}, sample_rate=8000, cache_size=2)
    samples, rate = router.synthesize("en", "hello")
    assert rate == 8000 and samples.size == 800
    router.synthesize("en", "hello")
    assert len(good.calls) == 1
    router._chains["hi"] = [None]
    with pytest.raises(TTSUnavailable):
        router.synthesize("hi", "नमस्ते")


def test_command_tts_reads_wav_from_stdout_without_files(tmp_path, monkeypatch):
    import sys

    monkeypatch.chdir(tmp_path)
    script = (
        "import sys,wave,io; b=io.BytesIO(); w=wave.open(b,'wb'); "
        "w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); "
        "w.writeframes(b'\\x00\\x00'*80); w.close(); sys.stdout.buffer.write(b.getvalue())"
    )
    engine = CommandTTS([sys.executable, "-c", script], sample_rate=8000)
    samples, rate = engine.synthesize("hello", "en", 160)
    assert rate == 8000 and samples.size == 80
    assert not list(tmp_path.iterdir())


class BlockingOutput(FakeOutput):
    def __init__(self):
        super().__init__(duration_s=0.02)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.order = []

    def play(self, clip):
        self.entered.set()
        self.release.wait(2)
        result = super().play(clip)
        self.order.append(clip.params["violation_id"])
        return result


def make_service(output, clock=None, bus=None, router=None, queue_max=10, langs=("en",)):
    clock = clock or Clock()
    bus = bus or EventBus(clock)
    audio = AudioService(sample_rate=8000)
    router = router or TTSRouter({"en": ["none"], "hi": ["none"]}, sample_rate=8000)
    service = AnnouncementService(bus, audio, router, {output.name: output}, Zones(), clock,
                                  languages=langs, queue_max=queue_max)
    return service, bus


def test_priority_queue_replaces_low_priority_and_never_overlaps(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    clock = Clock()
    output = BlockingOutput()
    service, bus = make_service(output, clock=clock, queue_max=2)
    bus.start()
    service.start()
    service.enqueue_violation(violation("first", "zebra_encroachment"))
    assert output.entered.wait(1)
    service.enqueue_violation(violation("low", "zebra_encroachment"))
    service.enqueue_violation(violation("red", "red_light_jump"))
    service.enqueue_violation(violation("stop", "stop_line_encroachment"))
    output.release.set()
    deadline = time.monotonic() + 2
    while service.status()["pending"] and time.monotonic() < deadline:
        time.sleep(0.01)
    service.stop()
    bus.stop()
    assert output.order == ["first", "red", "stop"]
    assert service.status()["counts"]["dropped"] == 1
    assert not list(tmp_path.iterdir())
    intervals = [(item["start"], item["end"]) for item in output.plays]
    assert all(left[1] <= right[0] for left, right in zip(intervals, intervals[1:]))


def test_expiry_duplicate_and_beep_only_fallback():
    clock = Clock()
    output = BlockingOutput()
    failing = SpeechEngine(fail=True)
    router = TTSRouter({"en": [failing]}, sample_rate=8000)
    service, bus = make_service(output, clock=clock, router=router)
    bus.start()
    service.start()
    ids = service.enqueue_violation(violation("duplicate"))
    assert output.entered.wait(1)
    assert ids and service.enqueue_violation(violation("duplicate")) == []
    service.enqueue_violation(violation("expired", ts=80))
    clock.value = 200
    output.release.set()
    deadline = time.monotonic() + 2
    while service.status()["pending"] and time.monotonic() < deadline:
        time.sleep(0.01)
    service.stop()
    bus.stop()
    assert service.status()["counts"]["tts_fallbacks"] == 1
    assert output.plays[0]["clip"].samples.size > 0
    assert service.status()["counts"]["dropped"] >= 1
    assert service.status()["timings_ms"]["violation_to_play_ms"]["p50"] is not None


def test_slow_tts_does_not_block_bus_publisher():
    clock = Clock()
    output = FakeOutput()
    slow = SpeechEngine(delay=0.15)
    router = TTSRouter({"en": [slow]}, sample_rate=8000)
    service, bus = make_service(output, clock=clock, router=router)
    bus.start()
    service.start()
    started = time.monotonic()
    bus.publish("violation.enriched", violation("slow"), source="test")
    publish_time = time.monotonic() - started
    assert publish_time < 0.05
    deadline = time.monotonic() + 2
    while service.status()["counts"]["played"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    service.stop()
    bus.stop()
    assert len(output.plays) == 1


def test_enrichment_uses_original_violation_metadata_from_bus():
    clock = Clock()
    output = FakeOutput()
    service, bus = make_service(output, clock=clock, langs=("en",))
    bus.start()
    service.start()
    bus.publish("violation.detected", violation("enriched-id"), source="test")
    bus.publish("violation.enriched", {
        "violation_id": "enriched-id",
        "plate": {"status": "verified", "text": "AB12"},
        "attributes": {"colour": "red", "rider_colour": "blue"},
    }, source="test")
    deadline = time.monotonic() + 2
    while service.status()["counts"]["played"] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    service.stop()
    bus.stop()
    text = output.plays[0]["clip"].params["text"]
    assert "two-wheeler" in text
    assert "Registration: ay, bee, one, two." in text


def test_zone_routes_to_configured_speaker_language():
    clock = Clock()
    output = FakeOutput()
    bus = EventBus(clock)
    service = AnnouncementService(
        bus, AudioService(sample_rate=8000),
        TTSRouter({"en": ["none"], "hi": ["none"]}, sample_rate=8000),
        {"browser": output}, Zones(), clock,
        routing={"stop_zone": {"speakers": [
            {"id": "browser", "languages": ["hi", "en"]}
        ]}},
        languages=("en", "hi"),
    )
    bus.start()
    service.start()
    queued = service.enqueue_violation(violation("routed", zone_ids=["stop_zone"]))
    deadline = time.monotonic() + 2
    while service.status()["pending"] and time.monotonic() < deadline:
        time.sleep(0.01)
    service.stop()
    bus.stop()
    assert len(queued) == 1
    assert output.plays[0]["clip"].params["lang"] == "hi"
    assert output.plays[0]["clip"].params["text"].startswith("ध्यान दें")


def test_browser_output_ttl_and_announce_api():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.announce import router
    from app.deps import get_announcement_service, get_browser_output

    clock = Clock()
    output = BrowserOutput(clock, ttl_s=1, max_clips=2)
    clip = AudioClip(np.ones(100, np.float32), 8000, "announcement",
                     {"announcement_id": "clip1", "text": "hello", "lang": "en"})
    output.play(clip)
    service, bus = make_service(FakeOutput(), clock=clock)
    service.start()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_announcement_service] = lambda: service
    app.dependency_overrides[get_browser_output] = lambda: output
    client = TestClient(app)
    response = client.get("/announce/stream?max_events=1&timeout_s=0.1")
    assert "clip1" in response.text
    assert client.get("/announce/clips/clip1.wav").headers["content-type"] == "audio/wav"
    assert "Start audio" in client.get("/announce/player").text
    assert client.get("/announce/status").status_code == 200
    assert client.get("/announce/log?limit=1").status_code == 200
    accepted = client.post("/announce/test", json={"lang": "en", "text": "Test warning"})
    assert accepted.status_code == 202
    assert accepted.json()["queued"] is True
    assert client.post("/announce/test", json={"lang": "xx", "text": "hello"}).status_code == 422
    assert client.post("/announce/test", json={"lang": "en", "text": "x" * 301}).status_code == 422
    clock.value += 2
    assert client.get("/announce/clips/clip1.wav").status_code == 404
    service.stop()
