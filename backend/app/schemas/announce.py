from pydantic import BaseModel, Field


class AnnouncementTestRequest(BaseModel):
    lang: str = Field(min_length=2, max_length=8)
    text: str = Field(min_length=1, max_length=300)
    zone: str = Field(default="", max_length=100)
