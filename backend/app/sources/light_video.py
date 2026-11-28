from __future__ import annotations

import json
import math
from typing import Dict, List, Optional, Sequence, Tuple, Union

import cv2
import numpy as np

from app.sources.base import LightObservation

Roi = Union[str, Sequence]

# Lit-lamp thresholds in OpenCV HSV (H 0-179). A lit lamp is both saturated and bright; an
# unlit red lamp is dark red (low V), so it never counts.
_MIN_S = 90
_MIN_V = 170
_HUES = {
    "red": ((0, 10), (170, 179)),  # red wraps around the hue circle: two bands
    "yellow": ((18, 35),),
    "green": ((40, 95),),
}
_MIN_LIT_FRACTION = 0.02  # lit pixels below this share of the ROI: nothing is lit
_FULL_LIT_FRACTION = 0.15  # at this share the lamp counts as fully lit (confidence factor 1)
_BOX_BGR = {"red": (0, 0, 255), "yellow": (0, 215, 255), "green": (0, 200, 0), "unknown": (200, 200, 200)}


def parse_roi(spec: Roi) -> Tuple[str, List[Tuple[float, float]]]:
    """ROI in NORMALISED 0-1 coordinates. Accepts a JSON string or a list:
    [x0, y0, x1, y1] -> ("rect", [(x0,y0),(x1,y1)]);  [[x,y], ...] (3+ points) -> ("poly", pts)."""
    try:
        data = json.loads(spec) if isinstance(spec, str) else spec
        if len(data) == 4 and all(isinstance(v, (int, float)) for v in data):
            x0, y0, x1, y1 = (float(v) for v in data)
            pts = [(x0, y0), (x1, y1)]
            kind = "rect"
        elif len(data) >= 3 and all(len(p) == 2 for p in data):
            pts = [(float(p[0]), float(p[1])) for p in data]
            kind = "poly"
        else:
            raise ValueError
    except Exception:
        raise ValueError(
            "ROI must be [x0,y0,x1,y1] or a polygon [[x,y],[x,y],[x,y],...] in 0-1 coordinates"
        ) from None
    if not all(math.isfinite(v) and 0.0 <= v <= 1.0 for p in pts for v in p):
        raise ValueError("ROI coordinates must be numbers between 0 and 1")
    if kind == "rect" and not (pts[0][0] < pts[1][0] and pts[0][1] < pts[1][1]):
        raise ValueError("ROI rect needs x0 < x1 and y0 < y1")
    return kind, pts


class VideoLightSource:
    """Reads the lamp colour from the pixels inside a region of interest. Stateless per frame:
    temporal smoothing belongs to LightService. Never guesses: returns "unknown" unless exactly
    one colour is clearly lit.

    confidence = lit-pixel factor * margin, where
      lit factor = min(1, share of ROI pixels lit in the winning colour / 0.15)
      margin     = (winner - runner-up) / winner      (two lit lamps -> margin ~ 0)
    Configure the ROI tightly around the lamp(s) so a lit lamp fills a good part of it.
    """

    name = "video"
    needs_frames = True

    def __init__(self, roi: Roi, min_conf: float = 0.6):
        self._kind, self._pts = parse_roi(roi)
        self._min_conf = float(min_conf)
        self._geom: Dict[Tuple[int, int], Tuple[int, int, int, int, Optional[np.ndarray]]] = {}

    @property
    def roi(self) -> Tuple[str, List[Tuple[float, float]]]:
        return self._kind, list(self._pts)

    # ------------------------------------------------------------ classification
    def observe(self, frame: Optional[np.ndarray], ts: float) -> LightObservation:
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3 or frame.size == 0:
            return LightObservation("unknown", 0.0, ts)
        h, w = frame.shape[:2]
        x0, y0, x1, y1, mask = self._geometry(w, h)
        hsv = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
        hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        lit = (sat >= _MIN_S) & (val >= _MIN_V)
        n_roi = int(mask.sum()) if mask is not None else lit.size
        if mask is not None:
            lit &= mask
        counts = {}
        for colour, bands in _HUES.items():
            sel = np.zeros_like(lit)
            for lo, hi in bands:
                sel |= (hue >= lo) & (hue <= hi)
            counts[colour] = int(np.count_nonzero(lit & sel))
        ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
        (best_c, best), (_, second) = ranked[0], ranked[1]
        if best == 0 or n_roi == 0:
            return LightObservation("unknown", 0.0, ts)
        frac = best / n_roi
        conf = min(1.0, frac / _FULL_LIT_FRACTION) * ((best - second) / best)
        if frac < _MIN_LIT_FRACTION or conf < self._min_conf:
            return LightObservation("unknown", round(conf, 3), ts)
        return LightObservation(best_c, round(conf, 3), ts)

    def _geometry(self, w: int, h: int):
        got = self._geom.get((w, h))
        if got is not None:
            return got
        xs = [p[0] for p in self._pts]
        ys = [p[1] for p in self._pts]
        x0, x1 = int(math.floor(min(xs) * w)), int(math.ceil(max(xs) * w))
        y0, y1 = int(math.floor(min(ys) * h)), int(math.ceil(max(ys) * h))
        x0, y0 = min(max(x0, 0), w - 1), min(max(y0, 0), h - 1)
        x1, y1 = min(max(x1, x0 + 1), w), min(max(y1, y0 + 1), h)
        mask = None
        if self._kind == "poly":
            poly = np.array([[round(px * w) - x0, round(py * h) - y0] for px, py in self._pts], np.int32)
            mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
            cv2.fillPoly(mask, [poly], 1)
            mask = mask.astype(bool)
        self._geom[(w, h)] = got = (x0, y0, x1, y1, mask)
        return got

    # ------------------------------------------------------------ debug overlay
    def draw_debug(self, frame: np.ndarray, state: str, label: str) -> np.ndarray:
        """Return a COPY of the frame with the ROI outline and `label` drawn on it."""
        out = frame.copy()
        h, w = out.shape[:2]
        colour = _BOX_BGR.get(state, _BOX_BGR["unknown"])
        if self._kind == "rect":
            (ax, ay), (bx, by) = self._pts
            cv2.rectangle(out, (round(ax * w), round(ay * h)), (round(bx * w), round(by * h)), colour, 2)
            org = (round(ax * w), max(14, round(ay * h) - 6))
        else:
            poly = np.array([[round(px * w), round(py * h)] for px, py in self._pts], np.int32)
            cv2.polylines(out, [poly], True, colour, 2)
            org = (int(poly[:, 0].min()), max(14, int(poly[:, 1].min()) - 6))
        cv2.putText(out, label, org, cv2.FONT_HERSHEY_SIMPLEX, 0.5, colour, 1, cv2.LINE_AA)
        return out
