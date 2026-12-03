from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.identity.domain.enums import WorkspaceRole, WorkspaceTheme
from app.modules.identity.service.dto import MyWorkspaceDTO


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


def workspace_detail(my_workspace: MyWorkspaceDTO) -> WorkspaceDetailResponse:
    return WorkspaceDetailResponse(
        id=my_workspace.workspace.id,
        name=my_workspace.workspace.name,
        theme=my_workspace.workspace.theme,
        role=my_workspace.role,
        created_at=my_workspace.workspace.created_at,
    )


class WorkspaceMemberResponse(BaseModel):
    user_id: UUID = Field(..., description="Unique user identifier")
    nickname: str | None = Field(..., description="User's nickname")
    display_name: str = Field(..., description="Displayed name of the user")
    avatar_url: str | None = Field(..., description="User avatar url")
    role: WorkspaceRole = Field(..., description="Role in the workspace")
    joined_at: datetime = Field(..., description="When the user joined the workspace")


class WorkspaceMembersResponse(BaseModel):
    items: list[WorkspaceMemberResponse] = Field(
        ..., description="Members in the order they joined"
    )


class UpdateWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", description="New workspace name")
    theme: WorkspaceTheme = Field(default=WorkspaceTheme.LIGHT, description="New color theme")
