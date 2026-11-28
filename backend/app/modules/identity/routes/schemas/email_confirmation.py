from pydantic import BaseModel, ConfigDict, EmailStr, Field


class ConfirmEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., description="Token from the confirmation link")


class ResendConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr = Field(..., description="Email to send the confirmation to again")
