from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

BLANK_TYPE = "about:blank"
PROBLEM_TYPE_PATH = "/problems/"
AUTHENTICATE_HEADER = "Cookie"


class ProblemDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = BLANK_TYPE
    title: str = Field(..., description="Problem title")
    status: int = Field(..., description="HTTP code")
    detail: str | None = Field(None, description="Problem detail")
    instance: str | None = Field(None, description="Request path")
    request_id: str | None = Field(None, description="Request id")
    errors: list[dict[str, Any]] | None = Field(None, description="Validation errors")
    quota: str | None = Field(None, description="Exhausted quota, for quota-exceeded")
    limit: int | None = Field(None, description="Quota limit, for quota-exceeded")
    existing_id: UUID | None = Field(
        None, description="What already exists, for conflicts such as ingredient-exists"
    )
    fields: list[str] | None = Field(
        None, description="Fields someone else has changed meanwhile, for edit-conflict"
    )
