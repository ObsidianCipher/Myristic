"""Tests for robust, fail-safe vehicle colour attributes."""
from __future__ import annotations

import cv2
import numpy as np
import pytest

from app.vision.attributes import (
    aggregate_colour,
    classify_pixels,
    extract_attributes,
    frame_weights,
    scene_check,
    sharpness,
)


def solid_frame(bgr: tuple[int, int, int], box=(300, 120, 700, 420)) -> np.ndarray:
    frame = np.full((540, 960, 3), 95, np.uint8)
    x1, y1, x2, y2 = box
    frame[y1:y2, x1:x2] = bgr
    return frame


@pytest.mark.parametrize("name,bgr", [
    ("red", (0, 0, 200)),
    ("orange", (0, 140, 255)),
    ("yellow", (30, 220, 230)),
    ("green", (40, 180, 40)),
    ("blue", (200, 30, 10)),
    ("white", (240, 240, 240)),
    ("grey", (120, 120, 120)),
    ("black", (15, 15, 15)),
    ("brown", (19, 69, 139)),
])
def test_clean_palette_colours_are_recognised(name, bgr):
    frame = solid_frame(bgr)
    assert extract_attributes(frame, (300, 120, 700, 420), "car")["body_colour"] == name


def test_dark_and_colour_cast_scenes_withhold_colour():
    frame = solid_frame((0, 0, 200))
    dark = np.clip(frame.astype(np.float32) / 255.0 ** 2.2 * 255.0, 0, 255).astype(np.uint8)
    assert extract_attributes(dark, (300, 120, 700, 420), "car")["scene_reason"] == "dark"

    cast = np.clip(frame.astype(np.float32) * np.array((0.75, 1.0, 1.25)), 0, 255).astype(np.uint8)
    result = extract_attributes(cast, (300, 120, 700, 420), "car")
    assert result["body_colour"] is None
    assert result["scene_reason"] == "colour_cast"


def test_glare_patch_is_withheld():
    patch = np.full((60, 60, 3), (0, 0, 200), np.uint8)
    patch[:, :40] = 255
    assert classify_pixels(patch).name is None


def test_sharpness_and_weighted_colour_vote():
    frame = solid_frame((0, 0, 200))
    cv2.rectangle(frame, (340, 150), (360, 170), (20, 20, 20), -1)
    assert sharpness(frame, (300, 120, 700, 420)) > 0
    assert frame_weights([100.0, 50.0, 1.0]) == [1.0, 0.5, 0.2]
    assert aggregate_colour(["blue", "blue", "red"], [0.9, 0.9, 0.9], [0.2, 0.2, 1.0]) == ("red", 0.9)
    assert aggregate_colour(["red", None, None], [0.9, 0, 0])[0] is None


def test_scene_check_needs_road_pixels():
    full = np.full((100, 100, 3), 95, np.uint8)
    assert scene_check(full, (0, 0, 100, 100)).reason == "no_reference"
