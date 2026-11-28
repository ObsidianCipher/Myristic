"""Pure 2-D geometry helpers used to configure and evaluate junction zones."""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np


EPSILON = 1e-9


def to_pixels(point: Sequence[float], frame_size: Sequence[int]) -> np.ndarray:
    """Map one normalised [0, 1] point to pixel coordinates."""
    w, h = int(frame_size[0]), int(frame_size[1])
    if w <= 0 or h <= 0:
        raise ValueError("frame_size must contain positive width and height")
    p = np.asarray(point, dtype=np.float64)
    if p.shape != (2,) or not np.all(np.isfinite(p)):
        raise ValueError("point must contain two finite coordinates")
    return np.array([p[0] * w, p[1] * h], dtype=np.float64)


def to_normalised(point: Sequence[float], frame_size: Sequence[int]) -> np.ndarray:
    """Map one pixel point to normalised [0, 1] coordinates."""
    w, h = int(frame_size[0]), int(frame_size[1])
    if w <= 0 or h <= 0:
        raise ValueError("frame_size must contain positive width and height")
    p = np.asarray(point, dtype=np.float64)
    if p.shape != (2,) or not np.all(np.isfinite(p)):
        raise ValueError("point must contain two finite coordinates")
    return np.array([p[0] / w, p[1] / h], dtype=np.float64)


def footprint_point(bbox_xyxy: Sequence[float]) -> np.ndarray:
    """Return the bottom-centre (vehicle footprint) of an xyxy bbox."""
    b = np.asarray(bbox_xyxy, dtype=np.float64)
    if b.shape != (4,) or not np.all(np.isfinite(b)):
        raise ValueError("bbox_xyxy must contain four finite coordinates")
    x1, y1, x2, y2 = b
    if x2 < x1 or y2 < y1:
        raise ValueError("bbox_xyxy must have x2 >= x1 and y2 >= y1")
    return np.array([(x1 + x2) / 2.0, y2], dtype=np.float64)


def point_in_polygon(point: Sequence[float], polygon: Sequence[Sequence[float]]) -> bool:
    """Return whether point is inside polygon; boundary and vertices count as inside."""
    p = np.asarray(point, dtype=np.float64)
    poly = np.asarray(polygon, dtype=np.float64)
    if p.shape != (2,) or poly.ndim != 2 or poly.shape[1] != 2 or len(poly) < 3:
        raise ValueError("point and polygon must contain valid 2-D coordinates")
    if not np.all(np.isfinite(p)) or not np.all(np.isfinite(poly)):
        raise ValueError("polygon coordinates must be finite")

    for i in range(len(poly)):
        a = poly[i]
        b = poly[(i + 1) % len(poly)]
        ab = b - a
        ap = p - a
        cross = float(ab[0] * ap[1] - ab[1] * ap[0])
        if abs(cross) <= EPSILON:
            dot = float(ap @ ab)
            if dot >= -EPSILON and dot <= float(ab @ ab) + EPSILON:
                return True

    inside = False
    x, y = p
    for i in range(len(poly)):
        a = poly[i]
        b = poly[(i + 1) % len(poly)]
        if (a[1] > y) != (b[1] > y):
            x_intersect = a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if x < x_intersect:
                inside = not inside
    return inside


def side_of_line(p: Sequence[float], a: Sequence[float], b: Sequence[float]) -> float:
    """Signed cross product of line direction b-a with p-a."""
    point = np.asarray(p, dtype=np.float64)
    start = np.asarray(a, dtype=np.float64)
    end = np.asarray(b, dtype=np.float64)
    if any(v.shape != (2,) for v in (point, start, end)):
        raise ValueError("line and point must contain two coordinates")
    if not np.all(np.isfinite(point)) or not np.all(np.isfinite(start)) or not np.all(np.isfinite(end)):
        raise ValueError("coordinates must be finite")
    direction = end - start
    if float(np.linalg.norm(direction)) <= EPSILON:
        raise ValueError("line endpoints must be distinct")
    return float(direction[0] * (point[1] - start[1]) - direction[1] * (point[0] - start[0]))


def _oriented_normal(a: Sequence[float], b: Sequence[float], approach_dir: Sequence[float]) -> np.ndarray:
    start = np.asarray(a, dtype=np.float64)
    end = np.asarray(b, dtype=np.float64)
    approach = np.asarray(approach_dir, dtype=np.float64)
    if approach.shape != (2,) or not np.all(np.isfinite(approach)):
        raise ValueError("approach_dir must contain two finite coordinates")
    approach_norm = float(np.linalg.norm(approach))
    if approach_norm <= EPSILON:
        raise ValueError("approach_dir must be non-zero")
    direction = end - start
    line_norm = float(np.linalg.norm(direction))
    if line_norm <= EPSILON:
        raise ValueError("line endpoints must be distinct")
    u = approach / approach_norm
    candidates = (np.array([-direction[1], direction[0]]) / line_norm,
                  np.array([direction[1], -direction[0]]) / line_norm)
    n = candidates[0]
    if float(n @ u) < 0:
        n = candidates[1]
    if abs(float(n @ u)) <= EPSILON:
        raise ValueError("approach_dir must not be parallel to the line")
    return n


def crossed_line(
    prev_pt: Sequence[float],
    cur_pt: Sequence[float],
    line: Sequence[Sequence[float]],
    approach_dir: Sequence[float],
) -> bool:
    """True only for an upstream-to-downstream strict crossing.

    A strict crossing requires prev to be upstream, cur to be downstream, and a non-collinear
    segment intersection. Touching the line, moving along it, and reversed movement are false.
    """
    prev = np.asarray(prev_pt, dtype=np.float64)
    cur = np.asarray(cur_pt, dtype=np.float64)
    pts = np.asarray(line, dtype=np.float64)
    if prev.shape != (2,) or cur.shape != (2,) or pts.shape != (2, 2):
        raise ValueError("points and line must contain valid 2-D coordinates")
    if not np.all(np.isfinite(prev)) or not np.all(np.isfinite(cur)) or not np.all(np.isfinite(pts)):
        raise ValueError("coordinates must be finite")
    n = _oriented_normal(pts[0], pts[1], approach_dir)
    prev_d = float((prev - pts[0]) @ n)
    cur_d = float((cur - pts[0]) @ n)
    if prev_d >= -EPSILON or cur_d <= EPSILON:
        return False
    if abs(cur_d - prev_d) <= EPSILON:
        return False

    # Collinear movement and segments that do not intersect the finite segment are excluded.
    line_dir = pts[1] - pts[0]
    seg_dir = cur - prev
    cross_line_seg = float(line_dir[0] * seg_dir[1] - line_dir[1] * seg_dir[0])
    if abs(cross_line_seg) <= EPSILON:
        return False
    q = prev - pts[0]
    line_t = float((q[0] * seg_dir[1] - q[1] * seg_dir[0]) / cross_line_seg)
    if not EPSILON < line_t < 1.0 - EPSILON:
        return False
    segment_t = float((-prev_d) / (cur_d - prev_d))
    return EPSILON < segment_t < 1.0 - EPSILON


def signed_distance_to_line(
    p: Sequence[float],
    line: Sequence[Sequence[float]],
    approach_dir: Sequence[float],
) -> float:
    """Oriented perpendicular signed distance; positive means downstream/past the line."""
    point = np.asarray(p, dtype=np.float64)
    pts = np.asarray(line, dtype=np.float64)
    if point.shape != (2,) or pts.shape != (2, 2):
        raise ValueError("point and line must contain valid 2-D coordinates")
    if not np.all(np.isfinite(point)) or not np.all(np.isfinite(pts)):
        raise ValueError("coordinates must be finite")
    n = _oriented_normal(pts[0], pts[1], approach_dir)
    return float((point - pts[0]) @ n)


def bbox_polygon_overlap(bbox_xyxy: Sequence[float], polygon: Sequence[Sequence[float]]) -> float:
    """Fraction of bbox area inside polygon, using exact polygon-clipping (Sutherland-Hodgman).

    This is resolution-independent: no pixel mask or raster grid is used. Degenerate polygons and
    boxes with zero area return 0.0.
    """
    b = np.asarray(bbox_xyxy, dtype=np.float64)
    poly = np.asarray(polygon, dtype=np.float64)
    if b.shape != (4,) or not np.all(np.isfinite(b)):
        raise ValueError("bbox_xyxy must contain four finite coordinates")
    if poly.ndim != 2 or poly.shape[1] != 2 or len(poly) < 3:
        raise ValueError("polygon must contain at least three 2-D points")
    if not np.all(np.isfinite(poly)):
        raise ValueError("polygon coordinates must be finite")
    x1, y1, x2, y2 = b
    if x2 < x1 or y2 < y1:
        raise ValueError("bbox_xyxy must have x2 >= x1 and y2 >= y1")
    box_area = (x2 - x1) * (y2 - y1)
    if box_area <= EPSILON:
        return 0.0

    def clip(output_poly, inside, intersect):
        if len(output_poly) == 0:
            return []
        result = []
        prev = np.asarray(output_poly[-1], dtype=np.float64)
        prev_in = inside(prev)
        for cur0 in output_poly:
            cur = np.asarray(cur0, dtype=np.float64)
            cur_in = inside(cur)
            if cur_in:
                if not prev_in:
                    result.append(intersect(prev, cur))
                result.append(cur)
            elif prev_in:
                result.append(intersect(prev, cur))
            prev, prev_in = cur, cur_in
        return result

    # Clip the bbox polygon by each polygon edge.  Signed area determines which side is inside,
    # so clockwise and counter-clockwise polygons behave identically.
    output = np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], dtype=np.float64)
    area2 = float(np.sum(poly[:, 0] * np.roll(poly[:, 1], -1) -
                         np.roll(poly[:, 0], -1) * poly[:, 1]))
    orientation = 1.0 if area2 >= 0 else -1.0
    for i in range(len(poly)):
        a = poly[i]
        b = poly[(i + 1) % len(poly)]

        def distance(p, aa=a, bb=b):
            return orientation * ((bb[0] - aa[0]) * (p[1] - aa[1]) -
                                  (bb[1] - aa[1]) * (p[0] - aa[0]))

        def intersect(p1, p2):
            d1 = distance(p1)
            d2 = distance(p2)
            den = d1 - d2
            if abs(den) <= EPSILON:
                return p1.tolist()
            t = d1 / den
            return (p1 + t * (p2 - p1)).tolist()

        output = clip(output, lambda p: distance(p) >= -EPSILON, intersect)

    if len(output) < 3:
        return 0.0
    out = np.asarray(output, dtype=np.float64)
    intersection_area = abs(float(np.sum(out[:, 0] * np.roll(out[:, 1], -1) -
                                         np.roll(out[:, 0], -1) * out[:, 1]) / 2.0))
    fraction = intersection_area / box_area
    return float(min(1.0, max(0.0, fraction)))
