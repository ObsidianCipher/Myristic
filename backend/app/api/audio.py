from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.deps import get_audio_service
from app.schemas.audio import AudioGenerateRequest
from app.services.audio_service import AudioService, TTSUnavailable

router = APIRouter(prefix="/audio", tags=["audio"])


@router.post("/generate")
def generate_audio(req: AudioGenerateRequest, svc: AudioService = Depends(get_audio_service)):
    """Generate audio in memory and return it as WAV. Nothing is written to disk."""
    try:
        if req.kind == "tone":
            clip = svc.generate_tone(req.freq_hz, req.duration_s, req.amplitude, req.shape,
                                     publish=req.publish_waveform)
        elif req.kind == "alert":
            clip = svc.generate_alert(req.severity, speak=req.text, voice=req.voice,
                                      speed=req.speed, publish=req.publish_waveform)
        else:
            if not req.text:
                raise ValueError("text is required for kind='speech'")
            clip = svc.generate_speech(req.text, req.voice, req.speed, publish=req.publish_waveform)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except TTSUnavailable as e:
        raise HTTPException(503, str(e))

    return Response(
        content=clip.to_wav(),
        media_type="audio/wav",
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "no-store",
            "X-Audio-Kind": clip.kind,
            "X-Audio-Duration": f"{clip.duration_s:.3f}",
        },
    )


@router.get("/events")
def audio_events(limit: int = Query(20, ge=1, le=100), svc: AudioService = Depends(get_audio_service)):
    """Recent generation log (metadata only, newest first, lives in RAM)."""
    return {"events": svc.recent_events(limit)}


@router.get("/status")
def audio_status(svc: AudioService = Depends(get_audio_service)):
    return svc.status()
