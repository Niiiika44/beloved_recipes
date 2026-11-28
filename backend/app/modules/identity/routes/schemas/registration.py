from pydantic import BaseModel, ConfigDict, EmailStr, Field


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr = Field(..., description="Email to sign in with")
    password: str = Field(..., description="Password, 8 to 128 characters")
    display_name: str = Field(..., description="Name shown to other users")
