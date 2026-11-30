from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.api.paths import API_V1_PREFIX, WORKSPACES_PATH
from app.modules.identity.routes.dependencies import (
    get_audit_events,
    get_rate_limiter,
    get_security_events,
    get_uow,
    require_nickname,
    require_workspace_member,
)
from app.modules.identity.routes.schemas.workspaces import (
    CreateWorkspaceRequest,
    UpdateWorkspaceRequest,
    WorkspaceDetailResponse,
    WorkspaceMemberResponse,
    WorkspaceMembersResponse,
)
from app.modules.identity.service.dto import (
    MyWorkspaceDTO,
    NewWorkspaceDTO,
    UserDTO,
    WorkspaceAccessDTO,
    WorkspaceChangesDTO,
)
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.ports.rate_limiter import RateLimiter
from app.modules.identity.service.ports.security_events import SecurityEvents
from app.modules.identity.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.service.workspaces import (
    create_workspace,
    get_workspace,
    list_members,
    update_workspace,
)

router = APIRouter(
    prefix=WORKSPACES_PATH,
    tags=["workspaces"],
    responses={
        401: {"description": "Missing, expired or invalid session"},
        403: {"description": "Nickname is not set yet"},
    },
)


def _detail(my_workspace: MyWorkspaceDTO) -> WorkspaceDetailResponse:
    return WorkspaceDetailResponse(
        id=my_workspace.workspace.id,
        name=my_workspace.workspace.name,
        theme=my_workspace.workspace.theme,
        role=my_workspace.role,
        created_at=my_workspace.workspace.created_at,
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=WorkspaceDetailResponse,
    summary="Create a workspace and become its owner",
    responses={
        201: {"description": "Workspace is created; Location points to it"},
        409: {"description": "The user already belongs to a workspace"},
        422: {"description": "Invalid request body or workspace name"},
        429: {"description": "Too many workspaces created; see Retry-After"},
        503: {"description": "Session store or rate limiter is unavailable"},
    },
)
async def post_workspace(
    request: CreateWorkspaceRequest,
    response: Response,
    current_user: Annotated[UserDTO, Depends(require_nickname)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    rate_limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> WorkspaceDetailResponse:
    created = await create_workspace(
        user=current_user,
        new=NewWorkspaceDTO(name=request.name, theme=request.theme),
        uow=uow,
        limiter=rate_limiter,
        events=events,
        audit=audit,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Location"] = f"{API_V1_PREFIX}{WORKSPACES_PATH}/{created.workspace.id}"
    return _detail(created)


@router.get(
    "/{workspace_id}",
    response_model=WorkspaceDetailResponse,
    summary="Get a workspace the current user belongs to",
    responses={
        404: {"description": "No such workspace, or the user is not its member"},
        422: {"description": "Workspace id is not a UUID"},
        503: {"description": "Session store is unavailable"},
    },
)
async def get_workspace_detail(
    response: Response,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> WorkspaceDetailResponse:
    my_workspace = await get_workspace(access=access, uow=uow)
    response.headers["Cache-Control"] = "no-store"
    return _detail(my_workspace)


@router.patch(
    "/{workspace_id}",
    response_model=WorkspaceDetailResponse,
    summary="Rename a workspace or change its theme",
    responses={
        404: {"description": "No such workspace, or the user is not its member"},
        422: {"description": "Invalid workspace id, request body or workspace name"},
        503: {"description": "Session store is unavailable"},
    },
)
async def patch_workspace(
    request: UpdateWorkspaceRequest,
    response: Response,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> WorkspaceDetailResponse:
    changes = WorkspaceChangesDTO(**request.model_dump(exclude_unset=True))
    updated = await update_workspace(access=access, changes=changes, uow=uow, audit=audit)
    response.headers["Cache-Control"] = "no-store"
    return _detail(updated)


@router.get(
    "/{workspace_id}/members",
    response_model=WorkspaceMembersResponse,
    summary="List members of a workspace the current user belongs to",
    responses={
        404: {"description": "No such workspace, or the user is not its member"},
        422: {"description": "Workspace id is not a UUID"},
        503: {"description": "Session store is unavailable"},
    },
)
async def get_workspace_members(
    response: Response,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> WorkspaceMembersResponse:
    members = await list_members(access=access, uow=uow)
    response.headers["Cache-Control"] = "no-store"
    return WorkspaceMembersResponse(
        items=[
            WorkspaceMemberResponse(
                user_id=member.user_id,
                nickname=member.nickname,
                display_name=member.display_name,
                avatar_url=member.avatar_url,
                role=member.role,
                joined_at=member.joined_at,
            )
            for member in members
        ]
    )
