"""Vision service: bounded camera-to-worker handoff, detection, and tracking."""
from __future__ import annotations

import collections
import logging
import threading
import time
from typing import Callable, Optional

import cv2
import numpy as np

from app.vision.tracker import ByteTracker

log = logging.getLogger("vision")

VisionCallback = Callable[[float, int, np.ndarray, list], None]


class VisionService:
    def __init__(self, camera, detector, tracker: ByteTracker, clock,
                 fps: float = 10.0, queue_size: int = 2):
        if fps <= 0:
            raise ValueError("VISION_FPS must be > 0")
        self.camera = camera
        self.detector = detector
        self.tracker = tracker
        self.clock = clock
        self.fps = float(fps)
        self._interval = 1.0/self.fps
        self._queue = collections.deque(maxlen=max(1,int(queue_size)))
        self._queue_cv = threading.Condition()
        self._subscribers=[]
        self._sub_lock=threading.Lock()
        self._stop=threading.Event()
        self._worker=None
        self._frame=None
        self._frame_id=0
        self._frame_ts=0.0
        self._tracks=[]
        self._tracks_lock=threading.Lock()
        self._queue_drops=0       # frames the bounded queue had to throw away (overload)
        self._frames_skipped=0    # stale frames discarded in favour of a newer one (normal decimation)
        self._frames_processed=0
        self._measured_fps=0.0
        self._prev_process=0.0
        self._latencies={"queue_wait_ms":collections.deque(maxlen=500),
                         "detect_ms":collections.deque(maxlen=500),
                         "track_ms":collections.deque(maxlen=500),
                         "total_ms":collections.deque(maxlen=500)}

    def start(self):
        if self._worker and self._worker.is_alive(): return
        self._stop.clear()
        self.camera.subscribe(self._on_frame)
        self._worker=threading.Thread(target=self._run,name="vision-worker",daemon=True)
        self._worker.start()

    def stop(self):
        self._stop.set()
        self.camera.unsubscribe(self._on_frame)
        with self._queue_cv:
            self._queue_cv.notify_all()
        if self._worker:
            self._worker.join(timeout=5)
            self._worker=None

    def _on_frame(self, frame, frame_id, ts):
        """Camera-thread callback: bounded drop-oldest queue, never detection work."""
        with self._queue_cv:
            if len(self._queue)==self._queue.maxlen:
                self._queue.popleft()
                self._queue_drops+=1
            self._queue.append((frame,frame_id,ts,time.monotonic()))
            self._queue_cv.notify()

    def _run(self):
        next_t=time.monotonic()
        while not self._stop.is_set():
            # Pace FIRST, holding no frame, so the frame taken below is as fresh as possible. (Taking a
            # frame and then sleeping until the next slot made every detection about one slot late.)
            delay=next_t-time.monotonic()
            if delay>0 and self._stop.wait(delay):
                break
            with self._queue_cv:
                got=self._queue_cv.wait_for(lambda: bool(self._queue) or self._stop.is_set(),0.5)
                if not got or self._stop.is_set():
                    continue
                # Always work on the NEWEST frame; anything older is stale by now.
                frame,frame_id,ts,queued_at=self._queue.pop()
                self._frames_skipped+=len(self._queue)
                self._queue.clear()
            now=time.monotonic()
            queue_wait=(now-queued_at)*1000.0
            # Fixed schedule, so the rate does not drift down by the processing time. If we are running
            # behind (a slow detector), start the next frame at once on the newest image: never a burst
            # of catch-up work on old frames.
            next_t=max(next_t+self._interval,now)
            detect_start=time.monotonic()
            try:
                detections=self.detector.detect(frame,ts)
            except Exception:
                log.exception("detector failed")
                detections=[]
            detect_ms=(time.monotonic()-detect_start)*1000.0
            track_start=time.monotonic()
            tracks=self.tracker.update(detections,ts)
            track_ms=(time.monotonic()-track_start)*1000.0
            total_ms=(time.monotonic()-queued_at)*1000.0
            for key,value in (("queue_wait_ms",queue_wait),("detect_ms",detect_ms),
                              ("track_ms",track_ms),("total_ms",total_ms)):
                self._latencies[key].append(value)
            with self._tracks_lock:
                self._frame=frame
                self._frame_id=frame_id
                self._frame_ts=ts
                self._tracks=list(tracks)
                self._frames_processed+=1
                if self._prev_process:
                    dt=now-self._prev_process
                    if dt>0:
                        inst=1.0/dt
                        self._measured_fps=inst if not self._measured_fps else 0.9*self._measured_fps+0.1*inst
                self._prev_process=now
            with self._sub_lock:
                subscribers=list(self._subscribers)
            for cb in subscribers:
                try:
                    cb(ts,frame_id,frame,list(tracks))
                except Exception:
                    log.exception("vision subscriber failed")

    def subscribe(self, callback):
        with self._sub_lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback):
        with self._sub_lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    def latest_tracks(self):
        with self._tracks_lock:
            return list(self._tracks)

    def debug_frame(self):
        with self._tracks_lock:
            if self._frame is None:
                return None
            frame=self._frame.copy(); tracks=list(self._tracks)
        for track in tracks:
            x1,y1,x2,y2=map(int,track.bbox)
            cv2.rectangle(frame,(x1,y1),(x2,y2),(0,220,255),2)
            cv2.putText(frame,f"#{track.id} {track.cls}",(x1,max(12,y1-5)),
                        cv2.FONT_HERSHEY_SIMPLEX,0.45,(255,255,255),1,cv2.LINE_AA)
            if len(track.trajectory)>1:
                pts=[(int(item[1][0]),int(item[1][1])) for item in track.trajectory]
                cv2.polylines(frame,[np.asarray(pts,dtype=np.int32)],False,(255,180,0),1)
        return frame

    def status(self):
        def percentiles(values):
            if not values:
                return {"p50":None,"p95":None}
            arr=np.asarray(sorted(values),dtype=np.float64)
            return {"p50":float(np.percentile(arr,50)),"p95":float(np.percentile(arr,95))}
        with self._tracks_lock:
            processed=self._frames_processed; tracks=len(self._tracks); fps=self._measured_fps
        with self._queue_cv:
            drops=self._queue_drops; skipped=self._frames_skipped
        return {"running":bool(self._worker and self._worker.is_alive()),
                "fps":round(fps,2),"frames_processed":processed,"tracks":tracks,
                "queue_drops":drops,"frames_skipped":skipped,"queue_size":len(self._queue),
                "latency_ms":{"queue_wait":percentiles(self._latencies["queue_wait_ms"]),
                              "detect":percentiles(self._latencies["detect_ms"]),
                              "track":percentiles(self._latencies["track_ms"]),
                              "total":percentiles(self._latencies["total_ms"])}}
