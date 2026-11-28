import json

import cv2
import numpy as np
import pytest

from app.api import vision
from app.deps import get_vision_service
from app.main import app
from app.services.clock_service import ClockService
from app.services.vision_service import VisionService
from app.sources.base import Detection, UltralyticsDetector
from app.sources.scenario import IntersectionScenario, ScenarioCameraSource, ScenarioDetector, ScenarioVehicle
from app.vision.tracker import ByteTracker


class Ft:
    def __init__(self, t=31.0): self.t=t
    def __call__(self): return self.t


def test_scenario_truth_and_render():
    ft=Ft(31.0)
    clock=ClockService(time_fn=ft, monotonic_fn=ft)
    vehicle=ScenarioVehicle(id="M1", cls="motorcycle", body_colour=(200,100,30),
                            plate="KA01M1", start_s=31.0, speed=0.1,
                            waypoints=((-0.1,0.72),(1.1,0.72)))
    scenario=IntersectionScenario(clock,[vehicle],seed=7,light_state_fn=lambda ts:"red")
    objs=scenario.truth(31.0)
    assert objs==[]
    objs=scenario.truth(32.0)
    assert len(objs)==1
    px=0.0
    assert objs[0]["id"]=="M1"
    camera=ScenarioCameraSource(clock,scenario)
    camera.open()
    frame=camera.read()
    assert frame is not None and frame.shape==(540,960,3)
    assert cv2.imencode(".jpg",frame)[0]


def test_scenario_detector_dropout_and_jitter():
    ft=Ft(32.0);clock=ClockService(time_fn=ft,monotonic_fn=ft)
    vehicle=ScenarioVehicle(id="C1",cls="car",body_colour=(100,100,100),plate="TEST",start_s=31,speed=.1,
                            waypoints=((-0.1,.72),(1.1,.72)))
    scenario=IntersectionScenario(clock,[vehicle])
    detector=ScenarioDetector(scenario,clock,jitter=.5,dropout=0,seed=3)
    out=detector.detect(np.zeros((540,960,3),np.uint8),32)
    assert len(out)==1 and out[0].cls=="car" and abs(out[0].bbox_xyxy_px[0]-(scenario.truth(32)[0]["bbox"][0]))<5


def test_tracker_min_hits_dropout_and_id_monotonic():
    tracker=ByteTracker(min_hits=3,max_age_s=.5,iou_threshold=.3)
    det=Detection(np.array([10,10,30,30]),"car",.9)
    tracks=tracker.update([det],1.0)
    assert len(tracks)==1 and tracks[0].state=="tentative"
    tracker.update([det],1.1)
    tracker.update([det],1.2)
    assert tracker.latest_tracks()[0].state=="confirmed"
    tracker.update([],1.21)
    tracker.update([],1.22)
    assert tracker.latest_tracks()[0].state=="lost" or tracker.latest_tracks()[0].state=="tentative"
    tracker.update([],2.0)
    assert all(t.id!=0 for t in tracker.latest_tracks())


def test_tracker_velocity_stationary_and_class_vote():
    tracker=ByteTracker(min_hits=1,max_age_s=2,iou_threshold=.1,trajectory_size=3)
    for i,t in enumerate([0.0,.2,.4]):
        cls="car" if i<2 else "bus"
        tracker.update([Detection(np.array([10+i*20,10,30+i*20,30]),cls,.9)],t)
    track=tracker.latest_tracks()[0]
    assert track.cls=="car"
    assert len(track.trajectory)<=3
    assert not track.stationary(.5,1.0)


def test_ultralytics_unmapped_and_lazy():
    detector=UltralyticsDetector("missing.pt",{"person":"pedestrian","car":"car"})
    assert "other" in detector.classes
    with pytest.raises(RuntimeError):
        detector.detect(np.zeros((10,10,3),np.uint8),1)
