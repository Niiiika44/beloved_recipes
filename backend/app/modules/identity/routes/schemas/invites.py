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


class InviteTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., max_length=64, description="Token from the invite link")


class InvitePreviewResponse(BaseModel):
    workspace_name: str = Field(..., description="Name of the workspace the invite leads to")
    member_count: int = Field(..., description="How many members the workspace has now")
    inviter: InviteAuthorResponse | None = Field(
        ..., description="Who created the invite; null if their account is deleted"
    )
    expires_at: datetime = Field(..., description="When the invite link stops working")
