from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CreateInviteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InviteAuthorResponse(BaseModel):
    nickname: str | None = Field(..., description="Nickname of the member who created the invite")
    display_name: str = Field(..., description="Displayed name of that member")


class InviteResponse(BaseModel):
    id: UUID = Field(..., description="Unique invite identifier")
    created_by: InviteAuthorResponse | None = Field(
        ..., description="Who created the invite; null if their account is deleted"
    )
    created_at: datetime = Field(..., description="When the invite was created")
    expires_at: datetime = Field(..., description="When the invite link stops working")


class CreatedInviteResponse(InviteResponse):
    url: str = Field(..., description="Invite link; shown only once")


class InvitesResponse(BaseModel):
    items: list[InviteResponse] = Field(..., description="Active invites, newest first")
