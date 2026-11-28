from pydantic import BaseModel, ConfigDict, Field


class GoogleNotMeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., description="Token from the Google-linked email")
