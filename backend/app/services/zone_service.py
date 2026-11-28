"""Zone service: loads, validates, edits, and stores per-camera geometry zones."""
from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import threading
from pathlib import Path
from typing import Callable, Optional

from pydantic import ValidationError

from app.schemas.zones import SceneConfig

log = logging.getLogger("zones")

ZoneSubscriber = Callable[[SceneConfig], None]


class ZoneService:
    def __init__(
        self,
        camera_service=None,
        path="config/zones.json",
        autosave: bool = False,
    ):
        if isinstance(camera_service, (str, os.PathLike)) and path == "config/zones.json":
            path, camera_service = camera_service, None
        self._camera = camera_service
        self.path = Path(path)
        self.autosave = bool(autosave)
        self._scenes: dict[str, SceneConfig] = {}
        self._lock = threading.RLock()
        self._subscribers: list[ZoneSubscriber] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            scenes = self._decode_file(data)
            loaded: dict[str, SceneConfig] = {}
            for scene in scenes:
                scene = SceneConfig.model_validate(scene)
                if scene.camera_id in loaded:
                    raise ValueError(f"duplicate camera_id '{scene.camera_id}'")
                loaded[scene.camera_id] = scene
            with self._lock:
                self._scenes = loaded
        except (json.JSONDecodeError, OSError, ValidationError, ValueError, TypeError) as exc:
            log.error("could not load zones file %s: %s", self.path, exc)
            with self._lock:
                self._scenes = {}

    @staticmethod
    def _decode_file(data):
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("scenes"), list):
            return data["scenes"]
        if isinstance(data, dict) and "camera_id" in data:
            return [data]
        if isinstance(data, dict):
            # Also accept a human-friendly mapping keyed by camera id.
            result = []
            for camera_id, value in data.items():
                if isinstance(value, dict):
                    item = dict(value)
                    item.setdefault("camera_id", camera_id)
                    result.append(item)
            return result
        raise ValueError("zones file must contain a list or object")

    def get_scene(self, camera_id: str) -> SceneConfig:
        with self._lock:
            try:
                return self._scenes[camera_id]
            except KeyError:
                raise KeyError(camera_id) from None

    def set_scene(self, scene: SceneConfig) -> SceneConfig:
        validated = SceneConfig.model_validate(scene)
        with self._lock:
            self._scenes[validated.camera_id] = validated
        if self.autosave:
            self.save()
        self._notify(validated)
        return validated

    def delete_scene(self, camera_id: str) -> SceneConfig:
        with self._lock:
            if camera_id not in self._scenes:
                raise KeyError(camera_id)
            removed = self._scenes.pop(camera_id)
        if self.autosave:
            self.save()
        self._notify(removed)
        return removed

    def save(self) -> None:
        """Atomically write the current scenes to one temp file in the target directory."""
        with self._lock:
            payload = {"scenes": [scene.model_dump(mode="json") for scene in
                                  sorted(self._scenes.values(), key=lambda s: s.camera_id)]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_name: Optional[str] = None
        try:
            fd, temp_name = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp",
                                             dir=str(self.path.parent))
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_name, self.path)
            temp_name = None
        finally:
            if temp_name is not None:
                try:
                    os.unlink(temp_name)
                except FileNotFoundError:
                    pass

    def zones_containing(self, camera_id: str, point) -> list:
        scene = self.get_scene(camera_id)
        from app.geometry import point_in_polygon, to_pixels

        p = to_pixels(point, scene.frame_size)
        pixel_zones = []
        import numpy as np
        for zone in scene.zones:
            pts = np.array([to_pixels(q, scene.frame_size) for q in zone.points])
            if zone.kind == "stop_line":
                a, b = pts
                ab = b - a
                length_sq = float(ab @ ab)
                if length_sq <= 0:
                    continue
                t = float((p - a) @ ab / length_sq)
                closest = a + max(0.0, min(1.0, t)) * ab
                if float(np.linalg.norm(p - closest)) <= 2.0:
                    pixel_zones.append(zone)
            elif point_in_polygon(p, pts):
                pixel_zones.append(zone)
        return pixel_zones

    def subscribe(self, callback: ZoneSubscriber) -> None:
        with self._lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: ZoneSubscriber) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    def status(self) -> dict:
        with self._lock:
            return {
                "path": str(self.path),
                "camera_count": len(self._scenes),
                "zone_count": sum(len(scene.zones) for scene in self._scenes.values()),
                "camera_ids": sorted(self._scenes),
                "autosave": self.autosave,
                "subscribers": len(self._subscribers),
            }

    def _notify(self, scene: SceneConfig) -> None:
        with self._lock:
            subscribers = list(self._subscribers)
        for callback in subscribers:
            try:
                callback(scene)
            except Exception:
                log.exception("zone subscriber failed")
