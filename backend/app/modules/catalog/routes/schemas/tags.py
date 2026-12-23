from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CreateTagRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., description="Tag name, up to 50 characters")


class RenameTagRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., description="New tag name, up to 50 characters")


class TagResponse(BaseModel):
    id: UUID = Field(..., description="Unique tag identifier")
    name: str = Field(..., description="Tag name")


class TagUsageResponse(TagResponse):
    recipe_count: int = Field(..., description="How many recipes of the workspace have this tag")


class TagsResponse(BaseModel):
    items: list[TagUsageResponse] = Field(
        ..., description="Tags of this workspace in alphabetical order"
    )
