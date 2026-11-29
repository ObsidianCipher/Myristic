"""The built-in demo must actually produce traffic, red-light runners, and violations.

It was inert because (1) the scenario treated vehicle start times as relative seconds but was given
the epoch clock, (2) the sample zones did not match the scenario's geometry, (3) the camera service
never exposed its scenario, so the detector, light and plate reader each saw a different world."""
from pathlib import Path

import numpy as np
import pytest

from app.services.camera_service import CameraService
from app.services.evidence import EvidenceBuffer
from app.services.violation_service import ViolationService
from app.services.zone_service import ZoneService
from app.sources import build_camera_source
from app.sources.camera_sim import SimCameraSource
from app.sources.light_sim import SimLightSource, parse_plan
from app.sources.scenario import (STOP_LINE_X, IntersectionScenario, ScenarioCameraSource,
                                  ScenarioDetector)
from app.vision.tracker import ByteTracker

ZONES = Path(__file__).resolve().parents[1] / "config" / "zones.scenario.json"
EPOCH = 1_795_922_400.0            # a realistic "now"; divisible by 20 and by 48
PLANS = ("green:8,yellow:2,red:10", "green:20,yellow:3,red:25")


class Clock:
    def __init__(self, t=EPOCH): self.t = t
    def now(self): return self.t


def aligned(seed=1, plan=PLANS[0], **kw):
    light = SimLightSource(Clock(), plan)
    scenario = IntersectionScenario(Clock(), seed=seed, loop=True, **kw)
    scenario.align_to_light(light.state_at, light.cycle_s)
    return scenario, light


def crossing_time(scenario, vehicle, step=0.02):
    """First time in the cycle at which the vehicle's centre passes the stop line."""
    prev = None
    for i in range(int(scenario.cycle_s * 2 / step)):
        t = i * step
        pos = scenario.position(vehicle, t)
        if pos is not None and prev is not None and prev < scenario.stop_x <= pos[0]:
            return t % scenario.cycle_s
        prev = pos[0] if pos is not None else None
    return None


def test_unlooped_scenario_is_empty_at_epoch_time_but_looped_is_not():
    # documents the original defect: absolute start_s against an epoch timestamp shows nothing
    plain = IntersectionScenario(Clock(), seed=1)
    assert all(plain.truth(EPOCH + k * 0.5) == [] for k in range(100))
    looped = IntersectionScenario(Clock(), seed=1, loop=True)
    assert any(looped.truth(EPOCH + k * 0.5) for k in range(100))


def test_camera_factory_builds_a_looping_scenario():
    source = build_camera_source("scenario:3", clock=Clock())
    assert source.scenario.loop is True and source.scenario.seed == 3


@pytest.mark.parametrize("plan", PLANS)
@pytest.mark.parametrize("seed", [1, 2, 3, 7])
def test_runners_cross_on_red_and_everyone_else_on_green(plan, seed):
    scenario, light = aligned(seed, plan)
    states, red_runners = [], 0
    for vehicle in scenario.vehicles:
        t = crossing_time(scenario, vehicle)
        assert t is not None, f"{vehicle.id} never reaches the stop line"
        state = light.state_at(t)
        states.append(state)
        red_runners += state == "red"
    assert "yellow" not in states
    assert red_runners == max(1, round(len(scenario.vehicles) * scenario.red_run_fraction))
    assert states.count("green") == len(states) - red_runners


def test_red_runners_clear_the_red_grace_period():
    scenario, light = aligned(1, PLANS[0])
    plan = parse_plan(PLANS[0])
    red_start = sum(d for s, d in plan if s != "red") if plan[-1][0] == "red" else None
    assert red_start is not None
    for vehicle in scenario.vehicles:
        t = crossing_time(scenario, vehicle)
        if light.state_at(t) == "red":
            assert t - red_start >= 0.9          # well past the 0.3 s grace
            assert t < scenario.cycle_s - 0.9    # and not at the very end of red


@pytest.mark.parametrize("plan", PLANS)
def test_no_vehicle_jumps_when_the_cycle_repeats(plan):
    scenario, _ = aligned(1, plan)
    c = scenario.cycle_s
    for vehicle in scenario.vehicles:
        before = scenario.position(vehicle, c * 3 - 0.02)
        after = scenario.position(vehicle, c * 3 + 0.02)
        if before is not None and after is not None:
            assert abs(after[0] - before[0]) < 0.01, f"{vehicle.id} teleported at the cycle boundary"


def test_every_vehicle_finishes_its_crossing_within_one_cycle():
    for plan in PLANS:
        scenario, _ = aligned(1, plan)
        for vehicle in scenario.vehicles:
            (x0, _), (x1, _) = vehicle.waypoints
            assert (x1 - x0) / vehicle.speed <= scenario.cycle_s


def test_start_times_stay_inside_the_cycle():
    scenario, _ = aligned(5, PLANS[0])
    assert all(0 <= v.start_s < scenario.cycle_s for v in scenario.vehicles)


def test_zones_file_matches_the_scenario_geometry():
    zones = ZoneService(path=ZONES)
    scene = zones.get_scene("cam0")
    source = build_camera_source("scenario", 640, 480, clock=Clock())
    scenario = source.scenario
    assert tuple(scene.frame_size) == (scenario.width, scenario.height) == (960, 540)
    stop = next(z for z in scene.zones if z.kind == "stop_line")
    (ax, ay), (bx, by) = stop.points
    assert ax == pytest.approx(bx, abs=1e-3)                       # vertical line, as drawn
    assert ax == pytest.approx(STOP_LINE_X, abs=1e-3) == pytest.approx(340 / 960, abs=1e-3)
    assert list(stop.approach) == [1.0, 0.0]                       # traffic moves left to right
    assert {z.kind for z in scene.zones} >= {"stop_line", "zebra", "signal_roi", "junction"}
    for vehicle in scenario.vehicles:                              # lanes lie along the stop line's span
        (x0, y0), (x1, y1) = vehicle.waypoints
        assert x1 > x0 and y0 == y1
        assert min(ay, by) < y0 < max(ay, by)


def test_signal_roi_covers_the_lamp_the_scenario_draws():
    scene = ZoneService(path=ZONES).get_scene("cam0")
    roi = next(z for z in scene.zones if z.kind == "signal_roi")
    xs, ys = zip(*roi.points)
    assert min(xs) * 960 <= 890 <= max(xs) * 960 and min(ys) * 540 <= 100 <= max(ys) * 540


def test_camera_service_exposes_its_scenario():
    scenario = IntersectionScenario(Clock(), seed=1)
    source = ScenarioCameraSource(Clock(), scenario)
    assert CameraService(source).scenario is scenario
    assert CameraService(SimCameraSource()).scenario is None


class _Vision:
    def subscribe(self, cb): pass
    def unsubscribe(self, cb): pass


class _Bus:
    def __init__(self): self.events = []
    def publish(self, topic, payload=None, source=""): self.events.append((topic, payload)); return None


class _PlanLight:
    """What LightService reports for a plan-driven signal."""
    def __init__(self, source): self.source = source
    def state_at(self, ts): return self.source.state_at(ts)
    def red_elapsed_s(self, ts):
        if self.source.state_at(ts) != "red":
            return None
        t = ts
        while self.source.state_at(t - 0.01) == "red":
            t -= 0.01
        return ts - t


def run_cycles(cycles, plan=PLANS[0], seed=1):
    scenario, light = aligned(seed, plan)
    detector = ScenarioDetector(scenario, Clock(), seed=seed, jitter=1.0, dropout=0.0,
                                false_positive_rate=0.0)
    tracker = ByteTracker()
    service = ViolationService(_Vision(), _PlanLight(light), ZoneService(path=ZONES), Clock(),
                               _Bus(), EvidenceBuffer(post_s=0.1))
    found, frame = [], np.zeros((540, 960, 3), np.uint8)
    for k in range(int(cycles * scenario.cycle_s * 10)):
        ts = EPOCH + k * 0.1
        tracks = tracker.update(detector.detect(frame, ts), ts)
        found += service.evaluate(ts, tracks)
    return scenario, found


def test_live_style_run_at_epoch_time_catches_each_red_runner_once_per_cycle():
    scenario, found = run_cycles(cycles=3)
    runners = max(1, round(len(scenario.vehicles) * scenario.red_run_fraction))
    assert [v.type for v in found] == ["red_light_jump"] * (runners * 3)
    assert len({v.track_id for v in found}) == len(found)          # no duplicates for one vehicle


def test_the_flagged_vehicle_is_the_scheduled_red_runner():
    scenario, found = run_cycles(cycles=1)
    light = aligned(1, PLANS[0])[1]
    runner = next(v for v in scenario.vehicles
                  if light.state_at(crossing_time(scenario, v)) == "red")
    assert [v.vehicle_class for v in found] == [runner.cls]
