from fastapi import APIRouter, Depends, HTTPException, Query

from app.deps import get_waveform_service
from app.services.waveform_service import WaveformService

router = APIRouter(prefix="/waveform", tags=["waveform"])


def _require(svc: WaveformService, channel: str) -> None:
    if not svc.has_channel(channel):
        raise HTTPException(404, f"Unknown channel '{channel}'")


@router.get("/channels")
def list_channels(svc: WaveformService = Depends(get_waveform_service)):
    return {"channels": svc.channels()}


@router.get("/{channel}")
def waveform(
    channel: str,
    seconds: float = Query(2.0, gt=0, le=30),
    points: int = Query(500, ge=2, le=5000),
    svc: WaveformService = Depends(get_waveform_service),
):
    """Last `seconds` of the channel as a min/max envelope with at most `points` buckets."""
    _require(svc, channel)
    return svc.get_waveform(channel, seconds, points)


@router.get("/{channel}/stats")
def waveform_stats(
    channel: str,
    seconds: float = Query(0.5, gt=0, le=30),
    svc: WaveformService = Depends(get_waveform_service),
):
    _require(svc, channel)
    return svc.get_stats(channel, seconds)


@router.get("/{channel}/spectrum")
def waveform_spectrum(
    channel: str,
    n_fft: int = Query(1024, ge=64, le=8192),
    svc: WaveformService = Depends(get_waveform_service),
):
    _require(svc, channel)
    return svc.get_spectrum(channel, n_fft)
