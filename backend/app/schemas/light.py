from pydantic import BaseModel, Field


class ForceRequest(BaseModel):
    state: str = Field(..., pattern="^(red|yellow|green|unknown)$")
    duration_s: float = Field(..., gt=0, le=3600, allow_inf_nan=False)
