import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.deps import get_clock_service, get_power_service
from app.main import app
from app.services.clock_service import ClockService
from app.services.power_service import PowerService, PowerThresholds
from app.sources import build_power_source
from app.sources.power_sim import SimPowerSource

BASE_T = 1_000_000.0


class FakeTime:
    def __init__(self, t=BASE_T):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt=1.0):
        self.t += dt


class ScriptedSource:
    """Replays readings from a list of dicts (missing keys get sane defaults). Not a sim."""

    name = "scripted"

    def __init__(self, readings):
        self._readings = list(readings)
        self._i = 0

    def read(self):
        r = self._readings[self._i % len(self._readings)]
        self._i += 1
        base = {"power_in_w": 50.0, "power_out_w": 35.0, "voltage_v": 12.0, "current_a": 2.9}
        return {**base, **r}


class FlakySource:
    name = "flaky"

    def __init__(self, fail_first=2):
        self.fail_first = fail_first
        self.calls = 0

    def read(self):
        self.calls += 1
        if self.calls <= self.fail_first:
            raise IOError("sensor offline")
        return {"power_in_w": 50.0, "power_out_w": 35.0, "voltage_v": 12.0, "current_a": 2.9}


def wait_until(pred, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def make_service(source, ft=None, **kw):
    """Service on a fake clock. Returns (service, fake_time); step it with sample_once()/advance()."""
    ft = ft or FakeTime()
    clock = ClockService(time_fn=ft, monotonic_fn=ft)
    return PowerService(source, clock, **kw), ft


def feed(svc, ft, readings_count, dt=1.0):
    for _ in range(readings_count):
        svc.sample_once()
        ft.advance(dt)


# ================================================================ sim source
def test_sim_values_are_in_sane_ranges():
    ft = FakeTime(0.0)
    src = SimPowerSource(seed=1, time_fn=ft)
    reads = []
    for _ in range(600):  # five sine periods
        reads.append(src.read())
        ft.advance(1.0)
    for r in reads:
        assert set(r) == {"power_in_w", "power_out_w", "voltage_v", "current_a"}
        assert all(isinstance(v, float) for v in r.values())
        assert 0.0 <= r["power_in_w"] <= 100.0
        assert 0.0 <= r["power_out_w"] < 80.0  # random spikes stay below the default limit
        assert 11.0 < r["voltage_v"] < 12.2
        assert r["current_a"] == pytest.approx(r["power_out_w"] / r["voltage_v"])
    outs = [r["power_out_w"] for r in reads]
    assert 30 < sum(outs) / len(outs) < 42  # ~35 W baseline (+ a little from random spikes)
    assert max(outs) > 45  # random spikes do happen


def test_sim_input_power_follows_a_120s_sine():
    ft = FakeTime(0.0)
    src = SimPowerSource(seed=3, time_fn=ft)
    ft.t = 30.0  # quarter period: peak
    assert src.read()["power_in_w"] > 90
    ft.t = 90.0  # three quarters: trough
    assert src.read()["power_in_w"] < 10
    ft.t = 120.0  # full period: midpoint again
    assert src.read()["power_in_w"] == pytest.approx(50, abs=10)


def test_sim_voltage_sags_under_load():
    ft = FakeTime(0.0)
    src = SimPowerSource(seed=4, time_fn=ft)
    calm = src.read()
    src.inject_spike(120, 10)
    loaded = src.read()
    assert loaded["voltage_v"] < calm["voltage_v"] - 0.5


def test_sim_seeded_rng_is_deterministic():
    def run(seed):
        ft = FakeTime(0.0)
        src = SimPowerSource(seed=seed, time_fn=ft)
        out = []
        for _ in range(300):
            out.append(src.read())
            ft.advance(1.0)
        return out

    assert run(42) == run(42)
    assert run(42) != run(43)


def test_sim_inject_spike_is_deterministic_and_expires():
    ft = FakeTime(0.0)
    src = SimPowerSource(seed=5, time_fn=ft)
    assert src.read()["power_out_w"] < 60
    src.inject_spike(95.0, 3.0)
    for _ in range(3):  # t = 0, 1, 2 -> inside the window
        assert src.read()["power_out_w"] == pytest.approx(95.0, abs=3.0)
        ft.advance(1.0)
    ft.advance(0.5)  # t = 3.5 -> expired
    assert src.read()["power_out_w"] < 70


@pytest.mark.parametrize("watts, duration", [(0, 1), (-5, 1), (50, 0), (50, -1),
                                             (float("nan"), 1), (50, float("inf"))])
def test_sim_inject_spike_validates_input(watts, duration):
    with pytest.raises(ValueError):
        SimPowerSource(seed=1).inject_spike(watts, duration)


def test_build_power_source():
    assert isinstance(build_power_source("sim"), SimPowerSource)
    assert isinstance(build_power_source(" sim "), SimPowerSource)
    with pytest.raises(ValueError, match="POWER_SOURCE"):
        build_power_source("modbus:/dev/ttyUSB0")


# ================================================================ sampling & history
def test_sample_once_stores_sample_with_clock_timestamp_and_net_power():
    svc, ft = make_service(ScriptedSource([{"power_in_w": 60.0, "power_out_w": 25.0}]))
    assert svc.latest() is None
    s = svc.sample_once()
    assert s is svc.latest()
    assert s.ts == BASE_T
    assert (s.power_in_w, s.power_out_w, s.net_w) == (60.0, 25.0, 35.0)


def test_timestamps_follow_the_clock_including_offset():
    svc, ft = make_service(ScriptedSource([{}]))
    svc._clock.set_offset(100.0)
    assert svc.sample_once().ts == BASE_T + 100.0


def test_history_is_a_fixed_size_ring():
    svc, ft = make_service(ScriptedSource([{}]), history_size=5)
    feed(svc, ft, 10)
    h = svc.history(seconds=1000, max_points=100)
    assert len(h) == 5
    assert h[0].ts == BASE_T + 5 and h[-1].ts == BASE_T + 9
    assert svc.status()["sample_count"] == 10  # total ever sampled
    assert svc.status()["samples_buffered"] == 5


def test_history_window_selects_recent_samples():
    svc, ft = make_service(ScriptedSource([{}]))
    feed(svc, ft, 100)  # ts = BASE_T .. BASE_T+99; clock now = BASE_T+100
    h = svc.history(seconds=10, max_points=500)  # cutoff = now-10 = BASE_T+90, inclusive
    assert [s.ts for s in h] == [BASE_T + i for i in range(90, 100)]
    ft.advance(1000)
    assert svc.history(seconds=10, max_points=500) == []


def test_history_downsamples_by_averaging_and_never_exceeds_max_points():
    readings = [{"power_in_w": float(i), "power_out_w": 2.0 * i} for i in range(100)]
    svc, ft = make_service(ScriptedSource(readings))
    feed(svc, ft, 100)

    h = svc.history(seconds=1000, max_points=10)
    assert len(h) == 10
    assert h[0].power_in_w == pytest.approx(4.5)  # mean(0..9)
    assert h[-1].power_in_w == pytest.approx(94.5)  # mean(90..99)
    assert h[0].power_out_w == pytest.approx(9.0)
    assert h[0].net_w == pytest.approx(h[0].power_in_w - h[0].power_out_w)
    assert h[0].ts == pytest.approx(BASE_T + 4.5)
    assert all(a.ts < b.ts for a, b in zip(h, h[1:]))

    for m in (1, 3, 7, 33, 99):  # uneven bucket sizes
        assert 1 <= len(svc.history(1000, m)) <= m
    assert len(svc.history(1000, 100)) == 100  # exactly max_points: untouched
    assert len(svc.history(1000, 500)) == 100  # fewer than max_points: untouched


def test_history_rejects_bad_arguments():
    svc, _ = make_service(ScriptedSource([{}]))
    with pytest.raises(ValueError):
        svc.history(seconds=0)
    with pytest.raises(ValueError):
        svc.history(seconds=10, max_points=0)


# ================================================================ stats
def test_stats_energy_integration_matches_hand_computation():
    # in : 100 W, 200 W, 100 W at t = 0, 10, 20 s
    #   trapezoids: (100+200)/2*10 + (200+100)/2*10 = 3000 W*s = 0.833333 Wh
    # out: constant 50 W for 20 s = 1000 W*s = 0.277778 Wh  -> efficiency 1000/3000 = 33.33 %
    svc, ft = make_service(ScriptedSource([
        {"power_in_w": 100.0, "power_out_w": 50.0, "voltage_v": 12.0},
        {"power_in_w": 200.0, "power_out_w": 50.0, "voltage_v": 11.0},
        {"power_in_w": 100.0, "power_out_w": 50.0, "voltage_v": 10.0},
    ]))
    feed(svc, ft, 3, dt=10.0)  # clock ends at t = 30 s

    st = svc.stats(seconds=100)
    assert st["n_samples"] == 3
    assert st["span_s"] == pytest.approx(20.0)
    assert st["energy_in_wh"] == pytest.approx(3000 / 3600, abs=1e-5)
    assert st["energy_out_wh"] == pytest.approx(1000 / 3600, abs=1e-5)
    assert st["efficiency_pct"] == pytest.approx(33.33, abs=0.01)
    assert st["avg_power_in_w"] == pytest.approx(133.3333, abs=1e-3)
    assert (st["min_power_in_w"], st["max_power_in_w"]) == (100.0, 200.0)
    assert (st["avg_power_out_w"], st["min_power_out_w"], st["max_power_out_w"]) == (50.0, 50.0, 50.0)
    assert st["avg_voltage_v"] == pytest.approx(11.0)


def test_stats_integrates_over_real_timestamps_not_sample_count():
    # uneven spacing: 60 W at t=0, 60 W at t=1, 60 W at t=11 -> 60 W for 11 s = 660 W*s
    svc, ft = make_service(ScriptedSource([{"power_in_w": 60.0, "power_out_w": 30.0}]))
    for dt in (1.0, 10.0, 0.0):
        svc.sample_once()
        ft.advance(dt)
    st = svc.stats(seconds=100)
    assert st["energy_in_wh"] == pytest.approx(660 / 3600, abs=1e-5)
    assert st["efficiency_pct"] == pytest.approx(50.0)


def test_stats_efficiency_is_null_when_input_is_about_zero():
    svc, ft = make_service(ScriptedSource([{"power_in_w": 0.0, "power_out_w": 35.0}]))
    feed(svc, ft, 5)
    st = svc.stats(seconds=100)
    assert st["efficiency_pct"] is None
    assert st["energy_in_wh"] == 0.0 and st["energy_out_wh"] > 0


def test_stats_handles_empty_window_and_single_sample():
    svc, ft = make_service(ScriptedSource([{"power_in_w": 80.0, "power_out_w": 40.0}]))
    empty = svc.stats(seconds=60)
    assert empty["n_samples"] == 0 and empty["avg_power_in_w"] is None and empty["efficiency_pct"] is None
    svc.sample_once()
    one = svc.stats(seconds=60)
    assert one["n_samples"] == 1 and one["energy_in_wh"] == 0.0
    assert one["efficiency_pct"] == pytest.approx(50.0)  # falls back to instantaneous out/in
    with pytest.raises(ValueError):
        svc.stats(seconds=0)


# ================================================================ alerts
def collect_alerts(svc):
    got = []
    svc.subscribe_alerts(got.append)
    return got


def test_over_power_alert_fires_once_per_breach_and_rearms():
    # limit 80 W, 2% hysteresis -> re-arm at <= 78.4 W
    outs = [50, 85, 90, 82, 70, 79, 85, 60]
    svc, ft = make_service(ScriptedSource([{"power_out_w": w, "current_a": 1.0} for w in outs]))
    alerts = collect_alerts(svc)
    feed(svc, ft, len(outs))
    assert [(a.kind, a.value, a.limit) for a in alerts] == [("over_power", 85, 80.0), ("over_power", 85, 80.0)]
    assert alerts[0].ts == BASE_T + 1 and alerts[1].ts == BASE_T + 6  # 1st breach, then after re-arm at 70


def test_hysteresis_prevents_chatter_near_the_limit():
    outs = [85, 79.5, 85, 79.9, 81, 70, 85]  # 79.5 is under the limit but inside the 2% band
    svc, ft = make_service(ScriptedSource([{"power_out_w": w, "current_a": 1.0} for w in outs]))
    alerts = collect_alerts(svc)
    feed(svc, ft, len(outs))
    assert len(alerts) == 2  # first breach, and the one after the real drop to 70
    assert [a.ts for a in alerts] == [BASE_T + 0, BASE_T + 6]


def test_exactly_at_the_limit_is_not_a_breach():
    svc, ft = make_service(ScriptedSource([{"power_out_w": 80.0, "voltage_v": 11.0, "current_a": 8.0}]))
    alerts = collect_alerts(svc)
    feed(svc, ft, 3)
    assert alerts == []


def test_under_voltage_alert_and_rearm_use_the_opposite_direction():
    # limit 11.0 V, 2% -> must recover to >= 11.22 V
    volts = [12.0, 10.9, 10.95, 11.1, 11.3, 10.8]
    svc, ft = make_service(ScriptedSource([{"voltage_v": v, "current_a": 1.0} for v in volts]))
    alerts = collect_alerts(svc)
    feed(svc, ft, len(volts))
    assert [(a.kind, a.value) for a in alerts] == [("under_voltage", 10.9), ("under_voltage", 10.8)]
    assert all(a.limit == 11.0 for a in alerts)


def test_over_current_alert_and_independent_kinds():
    svc, ft = make_service(ScriptedSource([
        {"current_a": 2.0},
        {"current_a": 9.0, "power_out_w": 90.0, "voltage_v": 10.0},  # trips all three at once
        {"current_a": 9.5, "power_out_w": 95.0, "voltage_v": 10.0},  # still breached: no repeats
    ]))
    alerts = collect_alerts(svc)
    feed(svc, ft, 3)
    assert sorted(a.kind for a in alerts) == ["over_current", "over_power", "under_voltage"]


def test_custom_thresholds_are_respected():
    svc, ft = make_service(
        ScriptedSource([{"power_out_w": 45.0, "current_a": 1.0}]),
        thresholds=PowerThresholds(max_power_out_w=40.0),
    )
    alerts = collect_alerts(svc)
    feed(svc, ft, 3)
    assert len(alerts) == 1 and alerts[0].limit == 40.0


def test_injected_spike_triggers_over_power_alert():
    ft = FakeTime(BASE_T)
    src = SimPowerSource(seed=7, time_fn=ft)
    clock = ClockService(time_fn=ft, monotonic_fn=ft)
    svc = PowerService(src, clock)
    alerts = collect_alerts(svc)

    feed(svc, ft, 20)  # ordinary load: nothing fires
    assert alerts == []

    src.inject_spike(95.0, 3.0)
    feed(svc, ft, 3)
    over = [a for a in alerts if a.kind == "over_power"]
    assert len(over) == 1  # three spike samples, still one alert
    assert over[0].value == pytest.approx(95.0, abs=3.0) and over[0].limit == 80.0

    feed(svc, ft, 5)  # spike over: re-armed
    src.inject_spike(95.0, 3.0)
    feed(svc, ft, 3)
    assert len([a for a in alerts if a.kind == "over_power"]) == 2


def test_recent_alerts_newest_first_limit_and_cap_of_50():
    outs = [90, 50] * 30  # alternating breach / recovery -> 30 alerts per pass
    svc, ft = make_service(ScriptedSource([{"power_out_w": w, "current_a": 1.0} for w in outs]))
    feed(svc, ft, len(outs))
    assert len(svc.recent_alerts(100)) == 30  # under the cap: all kept

    feed(svc, ft, len(outs))  # another pass -> 60 alerts in total
    recent = svc.recent_alerts(100)
    assert len(recent) == 50  # capped at the last 50
    assert [a.ts for a in recent] == sorted((a.ts for a in recent), reverse=True)  # newest first
    assert len(svc.recent_alerts(3)) == 3
    assert svc.recent_alerts(0) == []


# ================================================================ subscribers
def test_sample_subscribers_get_every_sample_and_are_isolated():
    svc, ft = make_service(ScriptedSource([{}]))
    good, bad_calls = [], []

    def bad(sample):
        bad_calls.append(sample)
        raise RuntimeError("boom")

    svc.subscribe(bad)
    svc.subscribe(good.append)
    feed(svc, ft, 4)
    assert len(bad_calls) == 4 and len(good) == 4
    assert good[-1] is svc.latest()

    svc.unsubscribe(good.append)  # bound methods compare equal, so this removes it
    feed(svc, ft, 2)
    assert len(good) == 4
    svc.unsubscribe(lambda s: None)  # unknown callback: no-op
    assert len(svc.history(1000, 100)) == 6  # a failing subscriber never blocked storage


def test_alert_subscribers_are_isolated_and_separate_from_sample_subscribers():
    svc, ft = make_service(ScriptedSource([{"power_out_w": 90.0, "current_a": 1.0}, {"power_out_w": 50.0, "current_a": 1.0}]))
    good_alerts, samples = [], []

    def bad_alert_cb(alert):
        raise RuntimeError("boom")

    svc.subscribe_alerts(bad_alert_cb)
    svc.subscribe_alerts(good_alerts.append)
    svc.subscribe(samples.append)
    feed(svc, ft, 4)  # 90, 50, 90, 50 -> two breaches
    assert len(good_alerts) == 2
    assert len(samples) == 4  # alerts never leak into the sample channel
    svc.unsubscribe_alerts(bad_alert_cb)
    svc.unsubscribe_alerts(good_alerts.append)
    feed(svc, ft, 2)
    assert len(good_alerts) == 2


# ================================================================ failures & thread
def test_source_exception_is_logged_and_does_not_store_a_sample(caplog):
    svc, ft = make_service(FlakySource(fail_first=1))
    with caplog.at_level("ERROR", logger="power"):
        assert svc.sample_once() is None
    assert "power source read failed" in caplog.text
    assert svc.latest() is None
    assert svc.sample_once() is not None  # next read works


@pytest.mark.parametrize("bad", [
    {"power_in_w": 1.0},  # missing keys
    {"power_in_w": "x", "power_out_w": 1, "voltage_v": 12, "current_a": 1},
    {"power_in_w": float("nan"), "power_out_w": 1, "voltage_v": 12, "current_a": 1},
])
def test_malformed_readings_are_skipped(bad):
    class Bad:
        name = "bad"

        def read(self):
            return bad

    svc, _ = make_service(Bad())
    assert svc.sample_once() is None
    assert svc.latest() is None


def test_background_thread_samples_and_survives_source_errors():
    clock = ClockService()
    src = FlakySource(fail_first=3)
    svc = PowerService(src, clock, sample_interval_s=0.02)
    seen = []
    svc.subscribe(seen.append)
    svc.start()
    try:
        assert wait_until(lambda: len(seen) >= 5)  # 3 failures, then it keeps going
        assert svc._thread.is_alive() and svc._thread.daemon
        assert src.calls >= 8
        st = svc.status()
        assert st["running"] is True and st["source"] == "flaky"
        assert st["sample_count"] >= 5 and st["last_sample_age_s"] < 1.0
    finally:
        svc.stop()
    assert svc.status()["running"] is False
    assert svc._thread is None
    n = len(seen)
    time.sleep(0.1)
    assert len(seen) == n  # really stopped


def test_service_can_restart_and_start_is_idempotent():
    svc = PowerService(ScriptedSource([{}]), ClockService(), sample_interval_s=0.02)
    svc.start()
    first = svc._thread
    svc.start()
    assert svc._thread is first
    assert wait_until(lambda: svc.latest() is not None)
    svc.stop()
    assert not first.is_alive()
    before = svc.status()["sample_count"]
    svc.start()
    assert wait_until(lambda: svc.status()["sample_count"] > before)
    svc.stop()


def test_status_before_and_after_first_sample():
    svc, ft = make_service(ScriptedSource([{}]), sample_interval_s=2.5)
    st = svc.status()
    assert st == {"running": False, "source": "scripted", "sample_count": 0, "samples_buffered": 0,
                  "history_size": 3600, "sample_interval_s": 2.5, "last_sample_age_s": None,
                  "alerts_buffered": 0}
    svc.sample_once()
    ft.advance(4.0)
    assert svc.status()["last_sample_age_s"] == pytest.approx(4.0)


def test_constructor_validation():
    clock = ClockService()
    with pytest.raises(ValueError):
        PowerService(ScriptedSource([{}]), clock, sample_interval_s=0)
    with pytest.raises(ValueError):
        PowerService(ScriptedSource([{}]), clock, history_size=0)


# ================================================================ API
@pytest.fixture
def api():
    """Real app + routers, with a fresh un-started PowerService on a fake clock injected.
    Nothing runs in the background (no lifespan), so the tests control every sample."""
    ft = FakeTime()
    sim = SimPowerSource(seed=11, time_fn=ft)
    clock = ClockService(time_fn=ft, monotonic_fn=ft)
    svc = PowerService(sim, clock)
    app.dependency_overrides[get_power_service] = lambda: svc
    app.dependency_overrides[get_clock_service] = lambda: clock
    try:
        yield TestClient(app), svc, sim, ft
    finally:
        app.dependency_overrides.pop(get_power_service, None)
        app.dependency_overrides.pop(get_clock_service, None)


def test_api_live_is_503_before_first_sample_then_returns_latest(api):
    client, svc, _, ft = api
    r = client.get("/power/live")
    assert r.status_code == 503
    svc.sample_once()
    r = client.get("/power/live")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"ts", "power_in_w", "power_out_w", "voltage_v", "current_a", "net_w"}
    assert body["ts"] == BASE_T
    assert body["net_w"] == pytest.approx(body["power_in_w"] - body["power_out_w"], abs=1e-3)


def test_api_history_and_downsampling(api):
    client, svc, _, ft = api
    feed(svc, ft, 120)
    r = client.get("/power/history?seconds=60&points=20")
    assert r.status_code == 200
    body = r.json()
    assert body["n_samples"] == len(body["samples"]) <= 20
    assert body["seconds"] == 60 and body["max_points"] == 20
    assert all(a["ts"] < b["ts"] for a, b in zip(body["samples"], body["samples"][1:]))
    # defaults
    d = client.get("/power/history").json()
    assert d["max_points"] == 200 and d["n_samples"] == 60


def test_api_stats(api):
    client, svc, _, ft = api
    assert client.get("/power/stats?seconds=60").json()["n_samples"] == 0  # empty is a valid answer
    feed(svc, ft, 30)
    st = client.get("/power/stats?seconds=60").json()
    assert st["n_samples"] == 30
    assert st["energy_in_wh"] >= 0 and "efficiency_pct" in st
    assert client.get("/power/stats").json()["window_s"] == 60


def test_api_alerts_after_a_spike(api):
    client, svc, sim, ft = api
    assert client.get("/power/alerts").json() == {"alerts": []}
    feed(svc, ft, 5)
    r = client.post("/power/sim/spike", json={"watts": 95, "duration_s": 5})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "watts": 95.0, "duration_s": 5.0}
    feed(svc, ft, 3)
    alerts = client.get("/power/alerts?limit=10").json()["alerts"]
    assert "over_power" in [a["kind"] for a in alerts]
    a = next(a for a in alerts if a["kind"] == "over_power")
    assert set(a) == {"ts", "kind", "value", "limit"} and a["limit"] == 80.0
    assert len(client.get("/power/alerts?limit=1").json()["alerts"]) == 1


def test_api_spike_is_409_on_a_non_sim_source():
    ft = FakeTime()
    svc = PowerService(ScriptedSource([{}]), ClockService(time_fn=ft, monotonic_fn=ft))
    app.dependency_overrides[get_power_service] = lambda: svc
    try:
        r = TestClient(app).post("/power/sim/spike", json={"watts": 95, "duration_s": 5})
    finally:
        app.dependency_overrides.pop(get_power_service, None)
    assert r.status_code == 409
    assert "scripted" in r.json()["detail"]


@pytest.mark.parametrize("url", [
    "/power/history?seconds=0",
    "/power/history?seconds=-5",
    "/power/history?seconds=3601",
    "/power/history?seconds=abc",
    "/power/history?points=1",
    "/power/history?points=5001",
    "/power/stats?seconds=0",
    "/power/stats?seconds=3601",
    "/power/alerts?limit=0",
    "/power/alerts?limit=51",
    "/power/alerts?limit=x",
])
def test_api_rejects_bad_query_params_with_422(api, url):
    assert api[0].get(url).status_code == 422


@pytest.mark.parametrize("body", [
    {},
    {"watts": 95},
    {"duration_s": 5},
    {"watts": 0, "duration_s": 5},
    {"watts": -10, "duration_s": 5},
    {"watts": 1001, "duration_s": 5},
    {"watts": 95, "duration_s": 0},
    {"watts": 95, "duration_s": 61},
    {"watts": "lots", "duration_s": 5},
])
def test_api_spike_rejects_bad_body_with_422(api, body):
    assert api[0].post("/power/sim/spike", json=body).status_code == 422


def test_api_wrong_method_and_unknown_path(api):
    client = api[0]
    assert client.get("/power/sim/spike").status_code == 405
    assert client.get("/power/nope").status_code == 404


def test_real_wiring_lifespan_starts_clock_and_power():
    with TestClient(app) as client:  # real singletons, real sim source
        assert wait_until(lambda: client.get("/power/live").status_code == 200)
        live = client.get("/power/live").json()
        assert abs(live["ts"] - time.time()) < 5
        assert 0 <= live["power_in_w"] <= 100
        assert get_power_service().status()["running"] is True
        assert client.get("/time").status_code == 200
    assert get_power_service().status()["running"] is False
    assert get_clock_service().status()["running"] is False
