from typing import Literal, Optional

from pydantic import BaseModel, Field


class AudioGenerateRequest(BaseModel):
    kind: Literal["tone", "alert", "speech"] = "tone"

    # tone
    freq_hz: float = Field(440, ge=20, le=20000)
    duration_s: float = Field(1.0, gt=0, le=60)
    amplitude: float = Field(0.5, gt=0, le=1)
    shape: Literal["sine", "square", "saw", "triangle"] = "sine"

    # alert (optional spoken text) and speech
    severity: Literal["low", "medium", "high"] = "medium"
    text: Optional[str] = Field(None, max_length=300)
    voice: str = "en"
    speed: int = Field(160, ge=80, le=300)

    # also draw the clip on the "audio" waveform channel
    publish_waveform: bool = True
