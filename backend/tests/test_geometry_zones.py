import json

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.deps import get_zone_service
from app.geometry import (
    bbox_polygon_overlap,
    crossed_line,
    footprint_point,
    point_in_polygon,
    side_of_line,
    signed_distance_to_line,
    to_normalised,
    to_pixels,
)
from app.main import app
from app.schemas.zones import SceneConfig, Zone
from app.services.zone_service import ZoneService


def make_scene(camera_id="cam0", stop=True):
    zones = []
    if stop:
        zones.append(Zone(id="stop", kind="stop_line", points=[[0.2, 0.5], [0.8, 0.5]],
                          approach=[0.0, 1.0], name="Stop"))
    zones.append(Zone(id="box", kind="junction", points=[[0.0, 0.0], [1.0, 0.0],
                                                         [1.0, 1.0], [0.0, 1.0]], name="Box"))
    return SceneConfig(camera_id=camera_id, frame_size=[640, 480], zones=zones)


@pytest.mark.parametrize("point,inside", [
    ([0.5, 0.5], True), ([0.0, 0.5], True), ([1.0, 1.0], True),
    ([1.0, 0.5], True), ([1.5, 0.5], False), ([-0.1, 0.5], False),
])
def test_point_in_polygon(point, inside):
    poly = [[0, 0], [1, 0], [1, 1], [0, 1]]
    assert point_in_polygon(point, poly) is inside


def test_coordinate_conversion_and_footprint():
    assert np.allclose(to_pixels([0.5, 0.25], [100, 200]), [50, 50])
    assert np.allclose(to_normalised([50, 50], [100, 200]), [0.5, 0.25])
    assert np.allclose(footprint_point([10, 20, 30, 50]), [20, 50])


def test_side_and_signed_distance():
    line = [[0, 5], [10, 5]]
    assert side_of_line([5, 6], *line) > 0
    assert side_of_line([5, 4], *line) < 0
    assert signed_distance_to_line([5, 6], line, [0, 1]) > 0
    assert signed_distance_to_line([5, 4], line, [0, 1]) < 0


@pytest.mark.parametrize("prev,cur,expected", [
    ([5, 4], [5, 6], True),
    ([5, 6], [5, 4], False),
    ([5, 5], [5, 6], False),
    ([5, 4], [5, 5], False),
    ([5, 4], [5, 4.1], False),
    ([4, 5], [6, 5], False),
])
def test_crossed_line_cases(prev, cur, expected):
    assert crossed_line(prev, cur, [[0, 5], [10, 5]], [0, 1]) is expected


def test_overlap_resolution_independence_and_fractions():
    bbox = [0, 0, 100, 100]
    full = [[-10, -10], [110, -10], [110, 110], [-10, 110]]
    outside = [[200, 200], [300, 200], [300, 300], [200, 300]]
    half = [[0, 0], [100, 0], [100, 50], [0, 50]]
    assert bbox_polygon_overlap(bbox, full) == 1.0
    assert bbox_polygon_overlap(bbox, outside) == 0.0
    assert bbox_polygon_overlap(bbox, half) == 0.5
    small_half = [[0, 0], [10, 0], [10, 5], [0, 5]]
    small = bbox_polygon_overlap([0, 0, 10, 10], small_half)
    assert abs(small - 0.5) < 1e-9


def test_zone_validation_rules():
    with pytest.raises(ValueError):
        Zone(id="x", kind="stop_line", points=[[0, 0], [1, 1]], name="X")
    with pytest.raises(ValueError):
        Zone(id="x", kind="stop_line", points=[[0, 0]], approach=[0, 1], name="X")
    with pytest.raises(ValueError):
        Zone(id="x", kind="stop_line", points=[[0, 0], [1, 0]], approach=[1, 0], name="X")
    with pytest.raises(ValueError):
        Zone(id="x", kind="zebra", points=[[0, 0], [1, 0]], name="X")
    with pytest.raises(ValueError):
        Zone(id="x", kind="junction", points=[[0, 0], [1, 1], [0, 1], [1, 0]], name="X")
    with pytest.raises(ValueError):
        Zone(id="x", kind="junction", points=[[0, 0], [1, 0], [2, 0]], name="X")


def test_scene_validation_and_save_load(tmp_path):
    path = tmp_path / "zones.json"
    svc = ZoneService(None, path)
    assert svc.status()["camera_count"] == 0
    svc.set_scene(make_scene())
    svc.save()
    assert path.exists()
    loaded = ZoneService(None, path)
    assert loaded.get_scene("cam0").camera_id == "cam0"


def test_missing_and_corrupt_file(tmp_path):
    missing = tmp_path / "missing.json"
    assert ZoneService(None, missing).status()["camera_count"] == 0
    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    assert ZoneService(None, bad).status()["camera_count"] == 0


def test_subscribers_set_delete_and_bad_callback(tmp_path):
    svc = ZoneService(None, tmp_path / "zones.json")
    seen = []
    svc.subscribe(lambda scene: seen.append(scene.camera_id))
    svc.subscribe(lambda scene: (_ for _ in ()).throw(RuntimeError("bad")))
    svc.set_scene(make_scene())
    assert seen == ["cam0"]
    svc.delete_scene("cam0")
    assert seen == ["cam0", "cam0"]
    assert svc.status()["camera_count"] == 0


def test_atomic_save_does_not_replace_existing_file(tmp_path, monkeypatch):
    path = tmp_path / "zones.json"
    path.write_text('{"scenes": []}', encoding="utf-8")
    svc = ZoneService(None, path)
    svc.set_scene(make_scene())
    monkeypatch.setattr(SceneConfig, "model_dump", lambda *a, **k: {"bad": object()})
    with pytest.raises(TypeError):
        svc.save()
    assert path.read_text(encoding="utf-8") == '{"scenes": []}'
    assert not list(tmp_path.glob("zones.json.*.tmp"))


class FakeCamera:
    def __init__(self, frame=None):
        self.frame = frame

    def get_latest(self):
        return None if self.frame is None else (self.frame, 1, 0.0)


def test_overlay_missing_frame_returns_503(tmp_path):
    svc = ZoneService(FakeCamera(None), tmp_path / "zones.json")
    svc.set_scene(make_scene())
    app.dependency_overrides[get_zone_service] = lambda: svc
    try:
        client = TestClient(app)
        assert client.get("/zones/cam0/overlay.jpg").status_code == 503
    finally:
        app.dependency_overrides.pop(get_zone_service, None)


def test_overlay_and_api_status(tmp_path):
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    camera = FakeCamera(frame)
    svc = ZoneService(camera, tmp_path / "zones.json")
    svc.set_scene(make_scene())
    app.dependency_overrides[get_zone_service] = lambda: svc
    try:
        with TestClient(app) as client:
            pass
    finally:
        app.dependency_overrides.pop(get_zone_service, None)

    app.dependency_overrides[get_zone_service] = lambda: svc
    try:
        client = TestClient(app)
        assert client.get("/zones").status_code == 200
        assert client.get("/zones/cam0").status_code == 200
        assert client.get("/zones/missing").status_code == 404
        r = client.get("/zones/cam0/overlay.jpg")
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/jpeg"
        decoded = cv2.imdecode(np.frombuffer(r.content, dtype=np.uint8), cv2.IMREAD_COLOR)
        assert decoded[240, 320, 2] > 200
        bad = {"camera_id": "other", "frame_size": [640, 480], "zones": []}
        assert client.put("/zones/cam0", json=bad).status_code == 422
        assert client.post("/zones/save").json()["saved"] is True
        assert client.delete("/zones/cam0").status_code == 200
        assert client.delete("/zones/cam0").status_code == 404
    finally:
        app.dependency_overrides.pop(get_zone_service, None)
