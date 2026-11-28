from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.identity.domain.enums import WorkspaceRole, WorkspaceTheme


class CreateWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., description="Workspace name, up to 100 characters")
    theme: WorkspaceTheme = Field(WorkspaceTheme.LIGHT, description="Color theme")


class WorkspaceDetailResponse(BaseModel):
    id: UUID = Field(..., description="Unique workspace identifier")
    name: str = Field(..., description="Workspace name")
    theme: WorkspaceTheme = Field(..., description="Color theme")
    role: WorkspaceRole = Field(..., description="Role of the current user")
    created_at: datetime = Field(..., description="When the workspace was created")
