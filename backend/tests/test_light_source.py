import cv2
import numpy as np

from app.sources import build_light_source
from app.sources.light_sim import SimLightSource, parse_plan
from app.sources.light_video import VideoLightSource, parse_roi

BGR = {"red": (0, 0, 255), "yellow": (0, 200, 255), "green": (0, 255, 0)}
ROI = [0.3, 0.2, 0.7, 0.8]


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def now(self):
        return self.t


def raises_value_error(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except ValueError:
        return True
    return False


# ---------------------------------------------------------------- sim plan
def test_sim_plan_states_at_boundaries_and_wraparound():
    clock = FakeClock(0.0)
    src = SimLightSource(clock, "green:20,yellow:3,red:25")  # cycle 48 s
    expect = [(0, "green"), (19.99, "green"), (20, "yellow"), (22.99, "yellow"), (23, "red"),
              (47.99, "red"), (48, "green"), (48 + 23, "red"), (480 + 5, "green")]
    for t, state in expect:
        clock.t = t
        obs = src.observe(None, t)
        assert obs.state == state and obs.confidence == 1.0 and obs.ts == t, t
    assert src.cycle_s == 48 and src.name == "sim" and src.needs_frames is False


def test_sim_phase_offset():
    clock = FakeClock(0.0)
    src = SimLightSource(clock, "green:20,yellow:3,red:25", phase_offset_s=23)
    assert src.observe(None, 0).state == "red"
    clock.t = 25
    assert src.observe(None, 25).state == "green"


def test_sim_invalid_plans_raise_value_error():
    for bad in ["", "   ", "green", "green:", "green:abc", "green:0", "green:-5", "green:nan",
                "green:inf", "blue:5", "green:5:6", "unknown:5", "green:5,,red:5", ",", None]:
        assert raises_value_error(parse_plan, bad), bad
    assert parse_plan(" Green : 5 , RED:2.5 ") == [("green", 5.0), ("red", 2.5)]


def test_sim_force_overrides_then_reverts():
    clock = FakeClock(0.0)
    src = SimLightSource(clock, "green:20,yellow:3,red:25")
    assert src.observe(None, 0).state == "green"
    src.force("red", 10)
    clock.t = 9.9
    assert src.observe(None, 9.9).state == "red"
    clock.t = 10.0
    assert src.observe(None, 10.0).state == "yellow" or src.observe(None, 10.0).state == "green"
    assert src.observe(None, 10.0).state == "green"  # plan position at t=10 is green again
    for bad in [("purple", 5), ("red", 0), ("red", -1), ("red", float("nan")), ("red", float("inf"))]:
        assert raises_value_error(src.force, *bad), bad


# ---------------------------------------------------------------- video classifier
def scene(w, h, colours=(), radius=0.17, bg=(20, 20, 20), centres=None, bgr_override=None):
    img = np.full((h, w, 3), bg, np.uint8)
    centres = centres or [(0.5, 0.5)] * len(colours)
    for c, (cx, cy) in zip(colours, centres):
        col = bgr_override or BGR[c]
        cv2.circle(img, (round(cx * w), round(cy * h)), round(radius * h), col, -1)
    return img


def test_red_yellow_green_recognised():
    src = VideoLightSource(ROI)
    for colour in ("red", "yellow", "green"):
        obs = src.observe(scene(320, 240, [colour]), 5.0)
        assert obs.state == colour and obs.confidence >= 0.9 and obs.ts == 5.0, colour
    assert src.needs_frames is True


def test_unlit_lamp_and_empty_scene_are_unknown():
    src = VideoLightSource(ROI)
    unlit_red = scene(320, 240, ["red"], bgr_override=(0, 0, 90))  # dark red housing
    assert src.observe(unlit_red, 0).state == "unknown"
    assert src.observe(scene(320, 240), 0).state == "unknown"
    assert src.observe(None, 0).state == "unknown"
    assert src.observe(np.zeros((0, 0, 3), np.uint8), 0).state == "unknown"


def test_two_lamps_lit_is_unknown():
    src = VideoLightSource(ROI)
    img = scene(320, 240, ["red", "green"], radius=0.12, centres=[(0.42, 0.5), (0.58, 0.5)])
    obs = src.observe(img, 0)
    assert obs.state == "unknown" and obs.confidence < 0.6


def test_brightness_variation():
    src = VideoLightSource(ROI)
    for v in (255, 220, 190):
        assert src.observe(scene(320, 240, ["red"], bgr_override=(0, 0, v)), 0).state == "red", v
    assert src.observe(scene(320, 240, ["green"], bgr_override=(0, 150, 0)), 0).state == "unknown"  # dim: not lit


def test_roi_offset_and_resolution_independence():
    src = VideoLightSource([0.6, 0.1, 0.9, 0.5])
    for w, h in [(320, 240), (640, 480), (1280, 720)]:
        img = scene(w, h, ["yellow"], radius=0.1, centres=[(0.75, 0.3)])
        assert src.observe(img, 0).state == "yellow", (w, h)
        # same lamp outside the region: ignored
        away = scene(w, h, ["yellow"], radius=0.1, centres=[(0.2, 0.8)])
        assert src.observe(away, 0).state == "unknown", (w, h)


def test_polygon_roi():
    poly = [[0.3, 0.2], [0.7, 0.2], [0.7, 0.8], [0.3, 0.8]]
    src = VideoLightSource(poly)
    assert src.observe(scene(320, 240, ["green"]), 0).state == "green"
    assert src.observe(scene(640, 480, ["green"]), 0).state == "green"


def test_roi_validation_and_factory():
    for bad in ["", "nope", "[0,0,1]", "[0.5,0.5,0.2,0.9]", "[0,0,2,1]", "[[0,0],[1,1]]", "[0,0,'a',1]",
                "[[0,0],[1,0],[1,'x']]"]:
        assert raises_value_error(parse_roi, bad), bad
    assert parse_roi("[0.1, 0.2, 0.3, 0.4]")[0] == "rect"
    assert build_light_source("video", roi="[0.1,0.1,0.5,0.5]").name == "video"
    assert build_light_source("sim", FakeClock()).name == "sim"
    assert raises_value_error(build_light_source, "sim")  # needs a clock
    assert raises_value_error(build_light_source, "plc")


def test_draw_debug_returns_annotated_copy():
    src = VideoLightSource(ROI)
    img = scene(320, 240, ["red"])
    out = src.draw_debug(img, "red", "raw:red 1.00 | state:red")
    assert out is not img and out.shape == img.shape and not np.array_equal(out, img)
