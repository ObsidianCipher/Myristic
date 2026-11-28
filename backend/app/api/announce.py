from __future__ import annotations

import json
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import StreamingResponse

from app.deps import get_announcement_service, get_browser_output
from app.nlg.text import supported_languages
from app.schemas.announce import AnnouncementTestRequest
from app.services.announcement_service import AnnouncementService
from app.sources.audio_outputs import BrowserOutput

router = APIRouter(prefix="/announce", tags=["announcements"])

_PLAYER_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Myristic announcements</title></head>
<body><button id="start">Start audio</button><p id="status">Audio is stopped.</p>
<script>
const button = document.getElementById("start");
const status = document.getElementById("status");
button.addEventListener("click", () => {
  button.disabled = true;
  status.textContent = "Listening for announcements.";
  const events = new EventSource("/announce/stream");
  const queue = [];
  let playing = false;
  events.onmessage = event => { queue.push(JSON.parse(event.data)); playNext(); };
  events.onerror = () => { status.textContent = "Connection interrupted; reconnecting."; };
  function playNext() {
    if (playing || queue.length === 0) return;
    playing = true;
    const item = queue.shift();
    const audio = new Audio(item.url);
    audio.onended = () => { playing = false; playNext(); };
    audio.onerror = () => { playing = false; playNext(); };
    audio.play().catch(() => { playing = false; status.textContent = "Press Start audio to enable playback."; });
  }
});
</script></body></html>"""


@router.get("/status")
def announcement_status(svc: AnnouncementService = Depends(get_announcement_service)):
    return svc.status()


@router.get("/log")
def announcement_log(limit: int = Query(50, ge=1, le=500),
                     svc: AnnouncementService = Depends(get_announcement_service)):
    return {"announcements": svc.log(limit)}


@router.get("/stream")
def announcement_stream(
    max_events: int = Query(0, ge=0, le=1000),
    timeout_s: float = Query(15.0, ge=0, le=300),
    output: BrowserOutput = Depends(get_browser_output),
):
    def generate():
        sent = 0
        deadline = time.monotonic() + timeout_s
        while max_events == 0 or sent < max_events:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            metadata = output.next_event(remaining)
            if metadata is None:
                break
            yield f"data: {json.dumps(metadata, ensure_ascii=False)}\n\n"
            sent += 1

    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@router.get("/clips/{clip_id}.wav")
def announcement_clip(clip_id: str, output: BrowserOutput = Depends(get_browser_output)):
    wav = output.get(clip_id)
    if wav is None:
        raise HTTPException(404, "Announcement clip not found or expired")
    return Response(content=wav, media_type="audio/wav",
                    headers={"Cache-Control": "no-store"})


@router.get("/player", response_class=Response)
def announcement_player():
    return Response(content=_PLAYER_HTML, media_type="text/html")


@router.post("/test", status_code=202)
def test_announcement(req: AnnouncementTestRequest,
                      svc: AnnouncementService = Depends(get_announcement_service)):
    if req.lang not in svc.languages or req.lang not in supported_languages():
        raise HTTPException(422, "Unsupported announcement language")
    if len(req.text) > 300:
        raise HTTPException(422, "Text must be at most 300 characters")
    try:
        ids = svc.enqueue_test(req.lang, req.text, req.zone)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"announcement_ids": ids, "queued": bool(ids)}
