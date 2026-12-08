from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class TransferOwnershipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: UUID = Field(..., description="Member who becomes the owner")
