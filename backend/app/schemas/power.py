from pydantic import BaseModel, Field


class SpikeRequest(BaseModel):
    watts: float = Field(..., gt=0, le=1000, allow_inf_nan=False)  # power_out_w while the spike lasts
    duration_s: float = Field(..., gt=0, le=60, allow_inf_nan=False)
