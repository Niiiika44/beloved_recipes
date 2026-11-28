from pydantic import BaseModel, ConfigDict, Field


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(..., description="User's current password")
    new_password: str = Field(..., description="New password to log in with")
