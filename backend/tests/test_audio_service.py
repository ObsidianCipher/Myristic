import io
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.audio_service import (
    ALERT_PATTERNS, AudioClip, AudioService, EspeakTTS, TTSUnavailable, parse_wav_bytes, resample,
)
from app.services.waveform_service import WaveformService


class FakeTTS:
    name = "fake"
    available = True

    def __init__(self):
        self.calls = 0

    def synthesize(self, text, voice, speed):
        self.calls += 1
        return np.full(8000, 0.3, np.float32), 8000  # 1 s at 8 kHz


def make_service(tts=None, waveform=None):
    return AudioService(waveform=waveform, tts=tts, sample_rate=16000, max_seconds=5)


def test_tone_length_peak_and_wav_encoding():
    clip = make_service().generate_tone(440, 0.5, 0.5)
    assert len(clip.samples) == 8000
    assert float(np.max(np.abs(clip.samples))) == pytest.approx(0.5, abs=0.01)
    assert abs(clip.samples[0]) < 0.01 and abs(clip.samples[-1]) < 0.01  # faded edges, no clicks

    with wave.open(io.BytesIO(clip.to_wav()), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 16000)
        assert w.getnframes() == 8000


@pytest.mark.parametrize("shape", ["sine", "square", "saw", "triangle"])
def test_all_shapes_generate(shape):
    clip = make_service().generate_tone(300, 0.2, 0.8, shape)
    assert clip.samples.dtype == np.float32
    assert float(np.max(np.abs(clip.samples))) <= 0.8 + 1e-6


@pytest.mark.parametrize("kwargs", [
    dict(freq_hz=5), dict(freq_hz=9000), dict(duration_s=0.001), dict(duration_s=99),
    dict(amplitude=0), dict(amplitude=1.5), dict(shape="noise"),
])
def test_invalid_tone_params_rejected(kwargs):
    with pytest.raises(ValueError):
        make_service().generate_tone(**kwargs)


def test_alert_patterns_scale_with_severity_and_validate():
    svc = make_service()
    durations = {s: svc.generate_alert(s).duration_s for s in ALERT_PATTERNS}
    assert durations["low"] < durations["medium"] < durations["high"]
    assert durations["medium"] == pytest.approx(sum(d for _, d in ALERT_PATTERNS["medium"]), abs=0.01)
    with pytest.raises(ValueError):
        svc.generate_alert("apocalyptic")


def test_speech_resamples_caches_and_requires_engine():
    tts = FakeTTS()
    svc = make_service(tts)
    clip = svc.generate_speech("hello")
    assert len(clip.samples) == 16000  # 8 kHz -> 16 kHz, still 1 s
    svc.generate_speech("hello")
    assert tts.calls == 1  # second call served from the RAM cache

    with pytest.raises(TTSUnavailable):
        make_service(None).generate_speech("hello")
    with pytest.raises(ValueError):
        svc.generate_speech("   ")
    with pytest.raises(ValueError):
        svc.generate_speech("x" * 301)


def test_alert_with_speech_and_graceful_skip():
    with_tts = make_service(FakeTTS()).generate_alert("low", speak="intruder")
    without = make_service(None).generate_alert("low", speak="intruder")
    assert with_tts.duration_s > without.duration_s + 0.9
    assert without.params["speech_skipped"] is True


def test_clip_is_published_to_waveform_channel():
    wf = WaveformService(None)
    svc = make_service(waveform=wf)
    svc.generate_tone(1000, 1.0, 0.5)
    sp = wf.get_spectrum("audio", 1024)
    assert sp["dominant_hz"] == pytest.approx(1000, abs=20)

    wf2 = WaveformService(None)
    make_service(waveform=wf2).generate_tone(1000, 0.5, publish=False)
    assert not wf2.has_channel("audio")


def test_events_hold_metadata_only_and_subscribers_are_isolated():
    svc = make_service()
    got = []
    svc.subscribe(lambda c, e: (_ for _ in ()).throw(RuntimeError("boom")))
    svc.subscribe(lambda c, e: got.append((c.kind, e["id"])))
    svc.generate_tone(440, 0.1)
    svc.generate_alert("low")
    ev = svc.recent_events()
    assert [e["kind"] for e in ev] == ["alert", "tone"]  # newest first
    assert all("samples" not in e for e in ev)
    assert got == [("tone", 1), ("alert", 2)]


def test_nothing_is_written_to_disk(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    svc = make_service(FakeTTS())
    svc.generate_tone(440, 0.2).to_wav()
    svc.generate_alert("high", speak="x").to_wav()
    svc.generate_speech("hello").to_wav()
    assert list(tmp_path.iterdir()) == []


def test_parse_wav_handles_streaming_header_and_resample():
    pcm = np.array([0, 16384, -16384], dtype="<i2").tobytes()
    header = (b"RIFF" + (0x7FFFFFFF).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little")
              + (1).to_bytes(2, "little") + (1).to_bytes(2, "little") + (22050).to_bytes(4, "little")
              + (44100).to_bytes(4, "little") + (2).to_bytes(2, "little") + (16).to_bytes(2, "little")
              + b"data" + (0xFFFFFFFF).to_bytes(4, "little"))  # bogus lengths, like espeak --stdout
    x, rate = parse_wav_bytes(header + pcm)
    assert rate == 22050 and np.allclose(x, [0, 0.5, -0.5])
    assert len(resample(np.zeros(22050, np.float32), 22050, 16000)) == 16000
    with pytest.raises(ValueError):
        parse_wav_bytes(b"not a wav at all, definitely not, nope nope nope nope nope")


@pytest.mark.skipif(not EspeakTTS().available, reason="espeak-ng not installed")
def test_real_espeak_speech():
    clip = AudioService(tts=EspeakTTS(), sample_rate=16000).generate_speech("alert")
    assert clip.duration_s > 0.2 and float(np.max(np.abs(clip.samples))) > 0.05


def test_api_endpoints():
    with TestClient(app) as client:
        r = client.post("/audio/generate", json={"kind": "tone", "freq_hz": 600, "duration_s": 0.3})
        assert r.status_code == 200
        assert r.headers["content-type"] == "audio/wav"
        assert r.content[:4] == b"RIFF"
        assert r.headers["x-audio-kind"] == "tone"

        r = client.post("/audio/generate", json={"kind": "alert", "severity": "high"})
        assert r.status_code == 200 and r.content[:4] == b"RIFF"

        assert client.post("/audio/generate", json={"kind": "tone", "freq_hz": 9000}).status_code == 422
        assert client.post("/audio/generate", json={"kind": "tone", "shape": "noise"}).status_code == 422
        assert client.post("/audio/generate", json={"kind": "speech"}).status_code == 422

        st = client.get("/audio/status").json()
        speech = client.post("/audio/generate", json={"kind": "speech", "text": "hello"})
        assert speech.status_code == (200 if st["tts_available"] else 503)

        events = client.get("/audio/events").json()["events"]
        assert events and "samples" not in events[0]

        chans = [c["name"] for c in client.get("/waveform/channels").json()["channels"]]
        assert "audio" in chans  # generated clips show up as a waveform channel
