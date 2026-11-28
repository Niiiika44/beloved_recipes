from pydantic import BaseModel, Field


class NicknameAvailabilityResponse(BaseModel):
    nickname: str | None = Field(..., description="Normalized nickname or null if incorrect format")
    available: bool = Field(..., description="Is nickname available to be taken")
    reason: str | None = Field(..., description="Reason of being unavailable")
