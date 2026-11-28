from pydantic import BaseModel, ConfigDict, EmailStr, Field


class PasswordForgotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr = Field(..., description="Email to send the reset password link")


class PasswordResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., description="Token from the reset link")
    password: str = Field(..., description="New password to log in with")
