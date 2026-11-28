from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.api.paths import API_V1_PREFIX, WORKSPACES_PATH
from app.modules.identity.routes.dependencies import (
    get_audit_events,
    get_rate_limiter,
    get_security_events,
    get_uow,
    require_nickname,
)
from app.modules.identity.routes.schemas.workspaces import (
    CreateWorkspaceRequest,
    WorkspaceDetailResponse,
)
from app.modules.identity.service.dto import NewWorkspaceDTO, UserDTO
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.ports.rate_limiter import RateLimiter
from app.modules.identity.service.ports.security_events import SecurityEvents
from app.modules.identity.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.service.workspaces import create_workspace

router = APIRouter(
    prefix=WORKSPACES_PATH,
    tags=["workspaces"],
    responses={
        401: {"description": "Missing, expired or invalid session"},
        403: {"description": "Nickname is not set yet"},
    },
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
    return WorkspaceDetailResponse(
        id=created.workspace.id,
        name=created.workspace.name,
        theme=created.workspace.theme,
        role=created.role,
        created_at=created.workspace.created_at,
    )
