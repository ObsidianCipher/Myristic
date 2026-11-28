from pydantic import BaseModel, Field


class TimezoneRequest(BaseModel):
    timezone: str = Field(..., min_length=1, max_length=64)  # IANA name, validated by the service


class OffsetRequest(BaseModel):
    # simulated clock skew, for testing only
    offset_s: float = Field(..., ge=-3600, le=3600, allow_inf_nan=False)
