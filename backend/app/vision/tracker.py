"""ByteTrack-style constant-velocity multi-object tracker using numpy only."""
from __future__ import annotations

import math
import threading
from collections import Counter, deque
from dataclasses import dataclass
from typing import Iterable

import numpy as np

from app.sources.base import Detection


@dataclass(frozen=True)
class TrackState:
    id: int
    cls: str
    conf: float
    bbox: tuple[float, float, float, float]
    footprint: tuple[float, float]
    velocity: tuple[float, float]
    state: str
    hits: int
    age_s: float
    trajectory: tuple

    def stationary(self, for_s: float, speed_px_s: float) -> bool:
        return stationary(self.trajectory, for_s, speed_px_s)


def stationary(trajectory, for_s: float, speed_px_s: float) -> bool:
    if len(trajectory) < 2:
        return False
    if isinstance(trajectory[-1][1], tuple):
        cutoff = trajectory[-1][0] - for_s
        pts = [(item[1][0], item[1][1]) for item in trajectory if item[0] >= cutoff]
        duration = max(trajectory[-1][0] - cutoff, 1e-9)
    else:
        cutoff = trajectory[-1][0] - for_s
        pts = [(item[1], item[2]) for item in trajectory if item[0] >= cutoff]
        duration = max(trajectory[-1][0] - cutoff, 1e-9)
    if len(pts) < 2:
        return False
    return math.hypot(pts[-1][0]-pts[0][0], pts[-1][1]-pts[0][1])/duration <= speed_px_s


def iou(a: np.ndarray, b: np.ndarray) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, float(x2-x1)) * max(0.0, float(y2-y1))
    area_a = max(0.0, float(a[2]-a[0])) * max(0.0, float(a[3]-a[1]))
    area_b = max(0.0, float(b[2]-b[0])) * max(0.0, float(b[3]-b[1]))
    union = area_a + area_b - inter
    return inter/union if union > 0 else 0.0


class _Kalman:
    def __init__(self, bbox, ts):
        cx, cy = (bbox[0]+bbox[2])/2, (bbox[1]+bbox[3])/2
        self.x = np.array([cx, cy, 0.0, 0.0], dtype=np.float64)
        self.P = np.eye(4)*100.0
        self.P[2:, 2:] *= 10.0
        self.last_ts = ts

    def predict(self, ts):
        dt = max(0.0, ts-self.last_ts)
        F = np.array([[1,0,dt,0],[0,1,0,dt],[0,0,1,0],[0,0,0,1]])
        self.x = F @ self.x
        self.P = F @ self.P @ F.T + np.eye(4)*max(1.0, dt)
        self.last_ts = ts

    def update(self, bbox, ts):
        z = np.array([(bbox[0]+bbox[2])/2, (bbox[1]+bbox[3])/2])
        H = np.array([[1,0,0,0],[0,1,0,0]])
        y = z-H @ self.x
        S = H @ self.P @ H.T + np.eye(2)*25.0
        K = self.P @ H.T @ np.linalg.inv(S)
        self.x = self.x + K @ y
        self.P = (np.eye(4)-K@H) @ self.P
        self.last_ts = ts

    def predicted_bbox(self, bbox):
        w, h = bbox[2]-bbox[0], bbox[3]-bbox[1]
        cx, cy = self.x[:2]
        return np.array([cx-w/2, cy-h/2, cx+w/2, cy+h/2])


class _Track:
    def __init__(self, track_id, det, ts, trajectory_size):
        self.id = track_id
        self.bbox = np.asarray(det.bbox_xyxy_px, dtype=np.float64).copy()
        self.conf = float(det.conf)
        self.kf = _Kalman(self.bbox, ts)
        self.state = "tentative"
        self.hits = 1
        self.age_s = 0.0
        self.last_seen = ts
        self.created = ts
        self.class_counts = Counter([det.cls])
        self.trajectory = deque(maxlen=max(1, trajectory_size))
        cx, cy = (self.bbox[0]+self.bbox[2])/2, self.bbox[3]
        self.trajectory.append((ts, cx, cy, *self.bbox))

    def snapshot(self):
        cx, cy = float(self.kf.x[0]), float(self.kf.x[1])
        top = max(self.class_counts.values())
        cls = next(k for k,v in self.class_counts.items() if v == top)
        traj = tuple((float(t), (float(x), float(y)),
                      tuple(float(v) for v in b))
                     for t,x,y,*b in self.trajectory)
        return TrackState(self.id, cls, self.conf, tuple(map(float,self.bbox)),
                          (cx,float(self.bbox[3])), (float(self.kf.x[2]),float(self.kf.x[3])),
                          self.state, self.hits, self.age_s, traj)


class ByteTracker:
    def __init__(self, min_hits=3, max_age_s=1.5, iou_threshold=0.3,
                 high_conf=0.5, low_conf=0.1, trajectory_size=30):
        self.min_hits = max(1,int(min_hits)); self.max_age_s=float(max_age_s)
        self.iou_threshold=float(iou_threshold); self.high_conf=float(high_conf)
        self.low_conf=float(low_conf); self.trajectory_size=int(trajectory_size)
        self.tracks=[]; self._next_id=1; self._lock=threading.Lock()

    def update(self, detections: Iterable[Detection], ts: float):
        dets=list(detections)
        with self._lock:
            for t in self.tracks:
                t.kf.predict(ts)
                t.age_s=ts-t.last_seen
            high=[d for d in dets if d.conf>=self.high_conf]
            low=[d for d in dets if self.low_conf<=d.conf<self.high_conf]
            unmatched=set(range(len(self.tracks))); unmatched_high=set(range(len(high)))
            matches=self._greedy(high, unmatched_high, unmatched)
            for ti,di in matches:
                self._match(self.tracks[ti],high[di],ts)
                unmatched.discard(ti); unmatched_high.discard(di)
            if low:
                for ti,di in self._greedy(low,set(range(len(low))),unmatched):
                    self._match(self.tracks[ti],low[di],ts)
                    unmatched.discard(ti)
            for ti in unmatched:
                if self.tracks[ti].age_s>self.max_age_s:
                    self.tracks[ti].state="removed"
                elif self.tracks[ti].state=="confirmed":
                    self.tracks[ti].state="lost"
            for di in unmatched_high:
                self.tracks.append(_Track(self._new_id(),high[di],ts,self.trajectory_size))
            for t in self.tracks:
                if t.age_s>self.max_age_s:
                    t.state="removed"
            snapshot=[t.snapshot() for t in self.tracks if t.state!="removed"]
            # Removed tracks leave for good. Keeping them grew memory and per-frame work without bound
            # and let a NEW vehicle in the same spot be matched to a dead track, inheriting its id and
            # its "confirmed" state. Ids stay monotonic (_next_id), so they are never reused.
            self.tracks=[t for t in self.tracks if t.state!="removed"]
            return snapshot

    step=update

    def _greedy(self,dets,det_indices,track_indices):
        candidates=[]
        for ti in track_indices:
            for di in det_indices:
                pred=self.tracks[ti].kf.predicted_bbox(self.tracks[ti].bbox)
                score=iou(pred,np.asarray(dets[di].bbox_xyxy_px))
                if score>=self.iou_threshold:
                    candidates.append((score,ti,di))
        candidates.sort(key=lambda x:(-x[0],x[1],x[2]))
        used_t=set();used_d=set();matches=[]
        for _,ti,di in candidates:
            if ti not in used_t and di not in used_d:
                used_t.add(ti);used_d.add(di);matches.append((ti,di))
        return matches

    def _match(self,t,det,ts):
        t.bbox=np.asarray(det.bbox_xyxy_px,dtype=np.float64).copy()
        t.conf=float(det.conf); t.kf.update(t.bbox,ts)
        t.hits+=1;t.last_seen=ts;t.age_s=0;t.class_counts[det.cls]+=1
        cx,cy=(t.bbox[0]+t.bbox[2])/2,t.bbox[3]
        t.trajectory.append((ts,cx,cy,*t.bbox))
        if t.hits>=self.min_hits:t.state="confirmed"

    def _new_id(self):
        value=self._next_id;self._next_id+=1;return value

    def latest_tracks(self):
        with self._lock:
            return [t.snapshot() for t in self.tracks if t.state!="removed"]

    def stationary(self, track, for_s, speed_px_s):
        if len(track.trajectory)<2:return False
        cutoff=track.trajectory[-1][0]-for_s
        if isinstance(track.trajectory[-1][1], tuple):
            pts=[r[1] for r in track.trajectory if r[0]>=cutoff]
        else:
            pts=[(r[1],r[2]) for r in track.trajectory if r[0]>=cutoff]
        if len(pts)<2:return False
        first,last=pts[0],pts[-1]; duration=max(track.trajectory[-1][0]-cutoff,1e-9)
        return math.hypot(last[0]-first[0],last[1]-first[1])/duration<=speed_px_s


Tracker = ByteTracker
MultiObjectTracker = ByteTracker
