from __future__ import annotations

import math
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


KIND_NAMES = ("stop_line", "zebra", "signal_roi", "junction")


def _cross(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_cross(a, b, c, d) -> bool:
    eps = 1e-9
    c1, c2 = _cross(a, b, c), _cross(a, b, d)
    c3, c4 = _cross(c, d, a), _cross(c, d, b)
    if ((c1 > eps and c2 < -eps) or (c1 < -eps and c2 > eps)) and \
       ((c3 > eps and c4 < -eps) or (c3 < -eps and c4 > eps)):
        return True
    if abs(c1) <= eps and min(a[0], b[0]) - eps <= c[0] <= max(a[0], b[0]) + eps and \
       min(a[1], b[1]) - eps <= c[1] <= max(a[1], b[1]) + eps:
        return True
    if abs(c2) <= eps and min(a[0], b[0]) - eps <= d[0] <= max(a[0], b[0]) + eps and \
       min(a[1], b[1]) - eps <= d[1] <= max(a[1], b[1]) + eps:
        return True
    if abs(c3) <= eps and min(c[0], d[0]) - eps <= a[0] <= max(c[0], d[0]) + eps and \
       min(c[1], d[1]) - eps <= a[1] <= max(c[1], d[1]) + eps:
        return True
    if abs(c4) <= eps and min(c[0], d[0]) - eps <= b[0] <= max(c[0], d[0]) + eps and \
       min(c[1], d[1]) - eps <= b[1] <= max(c[1], d[1]) + eps:
        return True
    return False


class Zone(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    kind: Literal["stop_line", "zebra", "signal_roi", "junction"]
    points: list[tuple[float, float]]
    approach: Optional[tuple[float, float]] = None
    name: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_zone(self):
        if not self.points:
            raise ValueError("points must not be empty")
        for x, y in self.points:
            if not (math.isfinite(x) and math.isfinite(y)):
                raise ValueError("zone point coordinates must be finite")
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                raise ValueError("zone points must be within 0-1 normalised coordinates")

        if self.kind == "stop_line":
            if len(self.points) != 2:
                raise ValueError("stop_line must have exactly 2 points")
            if self.approach is None:
                raise ValueError("stop_line requires an approach vector")
            dx, dy = self.approach
            if not (math.isfinite(dx) and math.isfinite(dy)):
                raise ValueError("approach vector must contain finite coordinates")
            ax, ay = self.points[0]
            bx, by = self.points[1]
            length = (dx * dx + dy * dy) ** 0.5
            line_len = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
            if length == 0:
                raise ValueError("approach vector must be non-zero")
            unit_x, unit_y = dx / length, dy / length
            cross = (bx - ax) * unit_y - (by - ay) * unit_x
            if line_len == 0:
                raise ValueError("stop_line endpoints must be distinct")
            if abs(cross) <= 1e-9:
                raise ValueError("approach vector must not be parallel to the stop line")
            self.approach = (unit_x, unit_y)
            return self

        if len(self.points) < 3:
            raise ValueError("polygons require at least 3 points")

        area2 = sum(
            self.points[i][0] * self.points[(i + 1) % len(self.points)][1]
            - self.points[(i + 1) % len(self.points)][0] * self.points[i][1]
            for i in range(len(self.points))
        )
        if abs(area2) <= 1e-9:
            raise ValueError("polygon must have non-zero area")

        n = len(self.points)
        for i in range(n):
            if abs(self.points[i][0] - self.points[(i + 1) % n][0]) <= 1e-9 and \
               abs(self.points[i][1] - self.points[(i + 1) % n][1]) <= 1e-9:
                raise ValueError("polygon may not contain duplicate adjacent points")
        for i in range(n):
            a, b = self.points[i], self.points[(i + 1) % n]
            for j in range(i + 1, n):
                c, d = self.points[j], self.points[(j + 1) % n]
                if i == j:
                    continue
                # Shared vertices are allowed only for adjacent edges.
                adjacent = j == (i + 1) % n or i == (j + 1) % n
                if not adjacent and _segments_cross(a, b, c, d):
                    raise ValueError("polygon must not self-intersect")
        return self


class SceneConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    camera_id: str = Field(min_length=1)
    frame_size: tuple[int, int]
    zones: list[Zone]

    @model_validator(mode="after")
    def validate_scene(self):
        w, h = self.frame_size
        if w <= 0 or h <= 0:
            raise ValueError("frame_size width and height must be positive")
        ids = [z.id for z in self.zones]
        if len(ids) != len(set(ids)):
            raise ValueError("zone ids must be unique within a scene")
        return self
