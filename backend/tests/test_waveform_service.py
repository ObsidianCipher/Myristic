import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.waveform_service import WaveformService
from app.sources.signal_sim import SimSignalSource


def wait_until(pred, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def sine(freq, rate, seconds, amp=0.5):
    t = np.arange(int(rate * seconds)) / rate
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def test_ring_buffer_wraps_and_keeps_order():
    svc = WaveformService(None, buffer_seconds=1.0)
    svc.push_samples("c", np.arange(250, dtype=np.float32) / 1000.0, 100)  # capacity = 100
    got = svc._get("c").read_last(100)
    assert np.allclose(got, np.arange(150, 250) / 1000.0)
    assert svc.channels()[0]["seconds_buffered"] == 1.0


def test_pcm16_conversion():
    svc = WaveformService(None)
    pcm = np.array([0, 16384, -16384, 32767], dtype="<i2").tobytes()
    svc.push_pcm16("audio", pcm, 8000)
    x = svc._get("audio").read_last(4)
    assert np.allclose(x, [0, 0.5, -0.5, 32767 / 32768], atol=1e-4)


def test_sample_rate_mismatch_rejected():
    svc = WaveformService(None)
    svc.push_samples("c", np.zeros(10, np.float32), 8000)
    with pytest.raises(ValueError):
        svc.push_samples("c", np.zeros(10, np.float32), 16000)


def test_stats_for_known_sine():
    svc = WaveformService(None)
    svc.push_samples("audio", sine(440, 8000, 1.0, amp=0.5), 8000)
    st = svc.get_stats("audio", seconds=1.0)
    assert st["peak"] == pytest.approx(0.5, abs=0.01)
    assert st["rms"] == pytest.approx(0.5 / np.sqrt(2), abs=0.01)


def test_spectrum_finds_dominant_frequency_and_amplitude():
    svc = WaveformService(None)
    svc.push_samples("audio", sine(440, 8000, 1.0, amp=0.5), 8000)
    sp = svc.get_spectrum("audio", n_fft=1024)
    assert sp["dominant_hz"] == pytest.approx(440, abs=10)
    assert max(sp["magnitude"]) == pytest.approx(0.5, abs=0.06)


def test_envelope_downsamples_and_keeps_peaks():
    svc = WaveformService(None)
    x = np.zeros(10000, np.float32)
    x[5000] = 1.0
    x[7000] = -1.0
    svc.push_samples("c", x, 10000)
    w = svc.get_waveform("c", seconds=1.0, max_points=100)
    assert len(w["min"]) == len(w["max"]) == 100
    assert max(w["max"]) == 1.0 and min(w["min"]) == -1.0


def test_sim_source_streams_and_notifies_subscribers():
    svc = WaveformService(SimSignalSource(1000), buffer_seconds=5, chunk_ms=20)
    seen = []
    lock = threading.Lock()

    def good(ch, chunk, rate, ts):
        with lock:
            seen.append((ch, len(chunk)))

    def bad(*a):
        raise RuntimeError("boom")

    svc.subscribe(bad)
    svc.subscribe(good)
    svc.start()
    try:
        assert wait_until(lambda: len(seen) >= 5)
        assert wait_until(lambda: svc.get_stats("signal_a", 1.0)["n_samples"] >= 1000, timeout=4)
        sp = svc.get_spectrum("signal_a", 1024)
        assert sp["dominant_hz"] == pytest.approx(5, abs=1.5)
    finally:
        svc.stop()


def test_unknown_channel_raises_keyerror():
    with pytest.raises(KeyError):
        WaveformService(None).get_stats("nope")


def test_api_endpoints():
    with TestClient(app) as client:
        # wait for the sim channel itself: other tests (audio) leave an "audio" channel in the shared
        # singleton, which made "any channel buffered" true before signal_a had any samples
        assert wait_until(lambda: any(
            c["name"] == "signal_a" and c["seconds_buffered"] > 0.3
            for c in client.get("/waveform/channels").json()["channels"]
        ))
        names = [c["name"] for c in client.get("/waveform/channels").json()["channels"]]
        assert "signal_a" in names and "signal_b" in names

        w = client.get("/waveform/signal_a?seconds=1&points=50").json()
        assert len(w["min"]) == 50

        assert "rms" in client.get("/waveform/signal_a/stats").json()
        sp = client.get("/waveform/signal_a/spectrum?n_fft=256").json()
        assert len(sp["freqs"]) == len(sp["magnitude"]) == 129

        assert client.get("/waveform/nope").status_code == 404
        assert client.get("/waveform/signal_a?points=1").status_code == 422
