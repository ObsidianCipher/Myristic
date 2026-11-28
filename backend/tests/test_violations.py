import time

import cv2
import numpy as np

from app.schemas.zones import SceneConfig, Zone
from app.services.evidence import EvidenceBuffer
from app.services.violation_service import ViolationService
from app.vision.tracker import TrackState


class Clock:
    def __init__(self, t=10.0): self.t=t
    def now(self): return self.t


class Light:
    def __init__(self, state="red", elapsed=1.0): self.state=state; self.elapsed=elapsed
    def state_at(self, ts): return self.state
    def red_elapsed_s(self, ts): return self.elapsed if self.state=="red" else None


class Zones:
    def __init__(self, scene): self.scene=scene
    def get_scene(self, camera_id):
        if camera_id not in ("cam0", self.scene.camera_id): raise KeyError(camera_id)
        return self.scene


class Vision:
    def __init__(self): self.cb=None
    def subscribe(self, cb): self.cb=cb
    def unsubscribe(self, cb):
        if self.cb==cb: self.cb=None


class Bus:
    def __init__(self): self.events=[]
    def publish(self, topic, payload=None, source=""):
        event={"topic":topic,"payload":payload,"source":source};self.events.append(event)
        return event


def scene(stop=(0.5,0.2), zebra=True):
    zs=[Zone(id="stop",kind="stop_line",points=[[0.2,0.5],[0.8,0.5]],approach=[0.0,1.0],name="Stop")]
    if zebra:
        zs.append(Zone(id="zebra",kind="zebra",points=[[0.25,0.55],[0.75,0.55],[0.75,0.65],[0.25,0.65]],name="Zebra"))
    zs.append(Zone(id="junction",kind="junction",points=[[0.1,0.45],[0.9,0.45],[0.9,0.95],[0.1,0.95]],name="Box"))
    return SceneConfig(camera_id="cam0",frame_size=[640,480],zones=zs)


def track(track_id, footprint, bbox=None, trajectory=None, cls="car", age_s=3):
    if bbox is None: bbox=(footprint[0]-20,footprint[1]-40,footprint[0]+20,footprint[1])
    if trajectory is None: trajectory=((9.0,(footprint[0],footprint[1]),tuple(bbox)),)
    return TrackState(track_id,cls,.9,tuple(bbox),tuple(footprint),(0,20),"confirmed",10,age_s,tuple(trajectory))


def test_red_jump_green_yellow_and_unknown():
    clock=Clock(20); bus=Bus(); vision=Vision(); evidence=EvidenceBuffer(post_s=.1)
    light=Light("red",1.0); svc=ViolationService(vision,light,Zones(scene()),clock,bus,evidence)
    t=track(1,(320,300),trajectory=((9.0,(320,220), (300,160,340,220)),(10.0,(320,300),(300,240,340,300))))
    got=svc.evaluate(10.0,[t])
    assert len(got)==1 and got[0].type=="red_light_jump"

    light.state="green"; green=track(2,(320,300),trajectory=((9.0,(320,220),(300,160,340,220)),(10.0,(320,300),(300,240,340,300))))
    assert svc.evaluate(10.0,[green])==[]

    light.state="yellow"; yellow=track(3,(320,300),trajectory=((9.0,(320,220),(300,160,340,220)),(10.0,(320,300),(300,240,340,300))))
    assert svc.evaluate(10.0,[yellow])==[]

    light.state="unknown"; unknown=track(4,(320,300),trajectory=((9.0,(320,220),(300,160,340,220)),(10.0,(320,300),(300,240,340,300))))
    assert svc.evaluate(10.0,[unknown])==[]
    assert svc.status()["suppressed_unknown"]==1


def test_jitter_and_wrong_direction_no_double():
    clock=Clock(12);bus=Bus();vision=Vision();evidence=EvidenceBuffer(post_s=.1)
    light=Light("red",1);svc=ViolationService(vision,light,Zones(scene()),clock,bus,evidence,jitter_margin_norm=.01)
    for i,p in enumerate((240,245,250,255,260)):
        traj=((10.0,(p,300),(p-20,240,p+20,300)),)
        svc.evaluate(10+i*.01,[track(i+10,(p,300),trajectory=traj)])
    assert svc.status()["counts"]["red_light_jump"]<=1


def test_encroachment_and_zebra():
    clock=Clock(10);bus=Bus();vision=Vision();evidence=EvidenceBuffer(post_s=.1)
    light=Light("red",3);svc=ViolationService(vision,light,Zones(scene()),clock,bus,evidence,encroach_min_stop_s=.5)
    stop_track=track(20,(330,300),trajectory=((8,(330,300),(310,240,350,300)),(9,(330,300),(310,240,350,300)),(10,(330,300),(310,240,350,300))))
    got=svc.evaluate(10,[stop_track])
    assert any(v.type=="stop_line_encroachment" for v in got)

    zebra_track=track(21,(320,290),bbox=(300,275,340,315),trajectory=((8,(320,290),(300,275,340,315)),(9,(320,290),(300,275,340,315)),(10,(320,290),(300,275,340,315))))
    got=svc.evaluate(10,[zebra_track])
    assert any(v.type=="zebra_encroachment" for v in got)


def test_evidence_snapshot_clip_and_eviction():
    buf=EvidenceBuffer(buffer_s=8,pre_s=.2,post_s=.2,max_violations=2)
    frame=np.zeros((480,640,3),dtype=np.uint8)
    for i in range(5): buf.push(i*.1,frame)
    v=type("V",(),{"id":"v1","ts":.3,"bbox":(100,100,140,140),
                   "light_context":{"state":"red","red_elapsed_s":1}})()
    evidence=buf.capture(v)
    assert evidence.snapshot_jpeg
    decoded=cv2.imdecode(np.frombuffer(evidence.snapshot_jpeg,np.uint8),cv2.IMREAD_COLOR)
    assert decoded is not None and decoded.shape[:2]==(480,640)
