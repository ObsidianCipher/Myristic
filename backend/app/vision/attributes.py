"""Non-biometric vehicle attributes from pixels: body colour and, for two-wheelers, rider apparel colour.

No faces, no people recognition: only the dominant colour of a fixed region inside the vehicle box,
reported as one of a small fixed palette (every name has a Hindi mapping in app/nlg/text.py).
A colour is only reported when enough of the sampled pixels agree; otherwise the result is None and
the announcement simply leaves the colour out.

The regions below are heuristics (roof/windscreen/shadows and rider posture will upset them on real
footage), so treat the thresholds as starting points to calibrate on real intersection video.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Optional, Sequence

import cv2
import numpy as np

COLOUR_NAMES = ("red", "orange", "yellow", "green", "blue", "white", "grey", "black", "brown")
TWO_WHEELERS = frozenset({"motorcycle", "bicycle"})
MIN_SIDE_PX = 12  # smaller crops are too coarse to classify
SHARPNESS_SIZE = 128     # crops are resized to this square before measuring, so near and far frames compare
MIN_FRAME_WEIGHT = 0.2   # a blurry frame still counts a little; it just cannot outvote sharp ones

# Scene reliability. The palette thresholds are absolute, so a dark or colour-cast frame makes them
# lie (brown -> red, grey -> black, white -> blue). The road beside and below the vehicle is the
# reference: if it is too dark, blown out, or visibly not neutral grey, no colour is reported.
# These numbers are calibrated on synthetic scenes (road ~95): wrong colours appeared once the road
# cast reached ~0.20 or the road fell below ~30. Re-calibrate on real intersection video.
SCENE_MARGIN = 0.2          # reference band width, as a fraction of the vehicle box
MIN_SCENE_PIXELS = 200      # fewer reference pixels than this: cannot judge, so do not trust
MIN_SCENE_BRIGHTNESS = 45   # median grey of the reference road, 0..255
MAX_SCENE_BRIGHTNESS = 240
MAX_SCENE_CAST = 0.15       # (max - min channel) / mean of the median road colour; neutral grey is 0
BLOWN_V, BLOWN_S = 250, 30  # near-white, near-colourless pixels are clipped highlights, not paint

# (x0, y0, x1, y1) as fractions of the vehicle box
BODY_REGION = (0.15, 0.30, 0.85, 0.85)          # cars, autos, buses, trucks
TWO_WHEELER_BODY_REGION = (0.20, 0.55, 0.80, 0.95)
RIDER_REGION = (0.30, 0.08, 0.70, 0.50)


@dataclass(frozen=True)
class ColourResult:
    name: Optional[str]  # None when the agreement is below the threshold
    share: float         # fraction of sampled pixels in the winning bin
    best: Optional[str]  # winning bin regardless of the threshold (diagnostics only)


def classify_pixels(bgr: np.ndarray, min_share: float = 0.45) -> ColourResult:
    """Dominant palette colour of a BGR patch."""
    if bgr is None or bgr.size == 0:
        return ColourResult(None, 0.0, None)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(np.int32)
    h, s, v = hsv[:, 0], hsv[:, 1], hsv[:, 2]
    black = v < 50
    achromatic = ~black & (s < 40)
    chromatic = ~black & ~achromatic
    conditions = [
        black,
        achromatic & (v >= 190),
        achromatic,
        chromatic & ((h < 8) | (h >= 170)),
        chromatic & (h >= 8) & (h <= 24) & (v < 150),   # dark orange-ish is brown
        chromatic & (h >= 8) & (h < 20),
        chromatic & (h >= 20) & (h < 35),
        chromatic & (h >= 35) & (h < 85),
        chromatic & (h >= 85) & (h < 135),              # cyan is called blue
    ]
    labels = np.select(conditions, np.arange(len(conditions)), default=-1)  # -1: purple/pink, no name
    # Clipped highlights (glare) say nothing about the paint. They get no vote but stay in the total,
    # so a patch that is mostly glare cannot reach the agreement threshold and stays unknown.
    labels = np.where((v >= BLOWN_V) & (s < BLOWN_S), -1, labels)
    names = ["black", "white", "grey", "red", "brown", "orange", "yellow", "green", "blue"]
    counts = np.bincount(labels[labels >= 0], minlength=len(names))
    total = labels.size
    top = int(np.argmax(counts))
    share = float(counts[top]) / total if total else 0.0
    best = names[top] if counts[top] else None
    return ColourResult(best if share >= min_share else None, share, best)


def crop_region(frame: np.ndarray, bbox: Sequence[float], region) -> Optional[np.ndarray]:
    """Cut a fractional sub-region out of a vehicle box, clipped to the frame."""
    if frame is None or frame.ndim != 3:
        return None
    x1, y1, x2, y2 = (float(c) for c in bbox)
    w, h = x2 - x1, y2 - y1
    if w <= 0 or h <= 0:
        return None
    fx0, fy0, fx1, fy1 = region
    H, W = frame.shape[:2]
    left = int(max(0, np.floor(x1 + w * fx0)))
    right = int(min(W, np.ceil(x1 + w * fx1)))
    top = int(max(0, np.floor(y1 + h * fy0)))
    bottom = int(min(H, np.ceil(y1 + h * fy1)))
    if right - left < MIN_SIDE_PX or bottom - top < MIN_SIDE_PX:
        return None
    return frame[top:bottom, left:right]


@dataclass(frozen=True)
class SceneCheck:
    ok: bool
    reason: Optional[str]  # None when ok; else "no_reference" | "dark" | "overexposed" | "colour_cast"
    brightness: float      # median grey of the reference road (0 when unmeasured)
    cast: float            # colour-cast score of the reference road (0 when unmeasured)


def scene_check(frame: np.ndarray, bbox: Sequence[float]) -> SceneCheck:
    """Is the lighting around this vehicle good enough to trust the colour palette?

    Samples the road to the left, right and below the box (never above: that is sky and buildings)
    and uses the per-channel median, so a neighbouring vehicle does not skew it."""
    if frame is None or frame.ndim != 3:
        return SceneCheck(False, "no_reference", 0.0, 0.0)
    x1, y1, x2, y2 = (float(c) for c in bbox)
    w, h = x2 - x1, y2 - y1
    if w <= 0 or h <= 0:
        return SceneCheck(False, "no_reference", 0.0, 0.0)
    height, width = frame.shape[:2]
    mx, my = max(8, int(SCENE_MARGIN * w)), max(8, int(SCENE_MARGIN * h))
    left, right, top, bottom = int(np.floor(x1)), int(np.ceil(x2)), int(np.floor(y1)), int(np.ceil(y2))
    bands = ((left - mx, top, left, bottom + my),           # left of the vehicle
             (right, top, right + mx, bottom + my),         # right of it
             (left - mx, bottom, right + mx, bottom + my))  # below it
    pixels = []
    for bx0, by0, bx1, by1 in bands:
        bx0, by0, bx1, by1 = max(0, bx0), max(0, by0), min(width, bx1), min(height, by1)
        if bx1 > bx0 and by1 > by0:
            pixels.append(frame[by0:by1, bx0:bx1].reshape(-1, 3))
    ref = np.concatenate(pixels) if pixels else np.empty((0, 3), np.uint8)
    if len(ref) < MIN_SCENE_PIXELS:
        return SceneCheck(False, "no_reference", 0.0, 0.0)
    median = np.median(ref, axis=0)
    brightness = float(np.median(cv2.cvtColor(ref.reshape(-1, 1, 3), cv2.COLOR_BGR2GRAY)))
    cast = float((median.max() - median.min()) / max(float(median.mean()), 1.0))
    if brightness < MIN_SCENE_BRIGHTNESS:
        reason = "dark"
    elif brightness > MAX_SCENE_BRIGHTNESS:
        reason = "overexposed"
    elif cast > MAX_SCENE_CAST:
        reason = "colour_cast"
    else:
        reason = None
    return SceneCheck(reason is None, reason, round(brightness, 1), round(cast, 3))


def extract_attributes(frame: np.ndarray, bbox: Sequence[float], vehicle_class: str,
                       min_share: float = 0.45, check_scene: bool = True) -> dict:
    """Per-frame attribute reading. Keys: body_colour, body_share and (two-wheelers) rider_colour,
    rider_share. Colours are None when unknown. Pedestrians get nothing. With check_scene (default)
    a frame whose surrounding road is too dark, blown out or colour-cast reports every colour as None
    and carries scene_reason saying why."""
    cls = str(vehicle_class or "other").lower()
    if cls == "pedestrian":
        return {}
    two_wheeler = cls in TWO_WHEELERS
    scene = scene_check(frame, bbox) if check_scene else None
    if scene is not None and not scene.ok:
        out = {"body_colour": None, "body_share": 0.0, "scene_reason": scene.reason}
        if two_wheeler:
            out.update({"rider_colour": None, "rider_share": 0.0})
        return out
    body = classify_pixels(crop_region(frame, bbox, TWO_WHEELER_BODY_REGION if two_wheeler else BODY_REGION),
                           min_share)
    out = {"body_colour": body.name, "body_share": round(body.share, 3)}
    if two_wheeler:
        rider = classify_pixels(crop_region(frame, bbox, RIDER_REGION), min_share)
        out.update({"rider_colour": rider.name, "rider_share": round(rider.share, 3)})
    return out


def sharpness(frame: np.ndarray, bbox: Sequence[float]) -> float:
    """Focus measure of a vehicle box: variance of the Laplacian on a fixed-size grey crop.

    Only meaningful RELATIVE to other frames of the same vehicle (see frame_weights). Returns 0.0
    when the box cannot be cropped, which frame_weights treats as "no information"."""
    crop = crop_region(frame, bbox, (0.0, 0.0, 1.0, 1.0))
    if crop is None:
        return 0.0
    grey = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    grey = cv2.resize(grey, (SHARPNESS_SIZE, SHARPNESS_SIZE), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(grey, cv2.CV_64F).var())


def frame_weights(sharpness_values: Sequence[float], floor: float = MIN_FRAME_WEIGHT) -> list:
    """Per-frame voting weight in [floor, 1]: each frame's sharpness relative to the sharpest frame.

    If no frame has any measurable sharpness (flat or uncroppable frames) every weight is 1.0, so
    the vote degrades to the plain one instead of silently down-weighting everything."""
    values = [max(0.0, float(v)) for v in sharpness_values]
    top = max(values, default=0.0)
    if top <= 0.0:
        return [1.0] * len(values)
    return [max(floor, v / top) for v in values]


def aggregate_colour(names: Sequence[Optional[str]], shares: Sequence[float],
                     weights: Optional[Sequence[float]] = None):
    """Weighted majority vote across frames. The winning colour needs MORE THAN HALF of the total
    weight of ALL sampled frames (unknown frames count against it), so a colour seen in one lucky
    frame out of three is not announced. With weights=None every frame weighs 1, which is the plain
    strict-majority rule. Returns (name|None, mean share of the frames that voted for the winner)."""
    total = len(names)
    if weights is None:
        weights = [1.0] * total
    elif len(weights) != total:
        raise ValueError("weights must have one entry per frame")
    totals = {}
    for name, weight in zip(names, weights):
        if name:
            totals[name] = totals.get(name, 0.0) + float(weight)
    if not totals:
        return None, 0.0
    name, won_weight = max(totals.items(), key=lambda item: item[1])
    if won_weight * 2 <= float(sum(weights)):
        return None, 0.0
    won = [s for n, s in zip(names, shares) if n == name]
    return name, round(sum(won) / len(won), 3)
