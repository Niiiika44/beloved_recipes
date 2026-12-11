from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Response, status

from app.api.idempotency import with_idempotency, withhold_response_body
from app.api.paths import API_V1_PREFIX, WORKSPACES_PATH
from app.modules.identity.routes.dependencies import (
    get_audit_events,
    get_idempotent_uow,
    get_public_base_url,
    get_rate_limiter,
    get_security_events,
    get_uow,
    require_nickname,
    require_workspace_member,
)
from app.modules.identity.routes.schemas.invites import (
    CreatedInviteResponse,
    CreateInviteRequest,
    InviteAuthorResponse,
    InviteResponse,
    InvitesResponse,
)
from app.modules.identity.routes.schemas.memberships import TransferOwnershipRequest
from app.modules.identity.routes.schemas.workspaces import (
    CreateWorkspaceRequest,
    UpdateWorkspaceRequest,
    WorkspaceDetailResponse,
    WorkspaceMemberResponse,
    WorkspaceMembersResponse,
    workspace_detail,
)
from app.modules.identity.service.dto import (
    InviteDTO,
    NewWorkspaceDTO,
    UserDTO,
    WorkspaceAccessDTO,
    WorkspaceChangesDTO,
)
from app.modules.identity.service.invites import create_invite, list_invites, revoke_invite
from app.modules.identity.service.memberships import (
    leave_workspace,
    remove_member,
    transfer_ownership,
)
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.ports.rate_limiter import RateLimiter
from app.modules.identity.service.ports.security_events import SecurityEvents
from app.modules.identity.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.service.workspaces import (
    create_workspace,
    delete_workspace,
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
        429: {
            "description": "Too many requests from this user or in this workspace; see Retry-After"
        },
    },
)


def _invite(invite: InviteDTO) -> InviteResponse:
    author = None
    if invite.created_by is not None:
        author = InviteAuthorResponse(
            nickname=invite.created_by.nickname, display_name=invite.created_by.display_name
        )
    return InviteResponse(
        id=invite.id, created_by=author, created_at=invite.created_at, expires_at=invite.expires_at
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=WorkspaceDetailResponse,
    summary="Create a workspace and become its owner",
    responses=with_idempotency(
        {
            201: {"description": "Workspace is created; Location points to it"},
            409: {"description": "The user already belongs to a workspace"},
            422: {"description": "Invalid request body or workspace name"},
            429: {
                "description": "Too many workspaces created, or too many requests from this user;"
                " see Retry-After"
            },
            503: {"description": "Session store or rate limiter is unavailable"},
        }
    ),
)
async def post_workspace(
    request: CreateWorkspaceRequest,
    response: Response,
    current_user: Annotated[UserDTO, Depends(require_nickname)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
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
    response.headers["Location"] = f"{API_V1_PREFIX}{WORKSPACES_PATH}/{created.workspace.id}"
    return workspace_detail(created)


@router.get(
    "/{workspace_id}",
    response_model=WorkspaceDetailResponse,
    summary="Get a workspace the current user belongs to",
    responses={
        404: {"description": "No such workspace, or the user is not its member"},
        422: {"description": "Workspace id is not a UUID"},
        503: {"description": "Session store or rate limiter is unavailable"},
    },
)
async def get_workspace_detail(
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> WorkspaceDetailResponse:
    my_workspace = await get_workspace(access=access, uow=uow)
    return workspace_detail(my_workspace)


@router.patch(
    "/{workspace_id}",
    response_model=WorkspaceDetailResponse,
    summary="Rename a workspace or change its theme",
    responses=with_idempotency(
        {
            404: {"description": "No such workspace, or the user is not its member"},
            422: {"description": "Invalid workspace id, request body or workspace name"},
            503: {"description": "Session store or rate limiter is unavailable"},
        }
    ),
)
async def patch_workspace(
    request: UpdateWorkspaceRequest,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> WorkspaceDetailResponse:
    changes = WorkspaceChangesDTO(**request.model_dump(exclude_unset=True))
    updated = await update_workspace(access=access, changes=changes, uow=uow, audit=audit)
    return workspace_detail(updated)


@router.get(
    "/{workspace_id}/members",
    response_model=WorkspaceMembersResponse,
    summary="List members of a workspace the current user belongs to",
    responses={
        404: {"description": "No such workspace, or the user is not its member"},
        422: {"description": "Workspace id is not a UUID"},
        503: {"description": "Session store or rate limiter is unavailable"},
    },
)
async def get_workspace_members(
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> WorkspaceMembersResponse:
    members = await list_members(access=access, uow=uow)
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


@router.post(
    "/{workspace_id}/invites",
    status_code=status.HTTP_201_CREATED,
    response_model=CreatedInviteResponse,
    summary="Create a one-time invite link to the workspace",
    responses=with_idempotency(
        {
            201: {"description": "Invite is created; the link is shown only in this response"},
            404: {"description": "No such workspace, or the user is not its member"},
            409: {
                "description": "Quota of members or active invites is exhausted (quota-exceeded)"
            },
            422: {"description": "Invalid workspace id or request body"},
            429: {
                "description": "Too many invites created in this workspace today, or too many"
                " requests from this user or in this workspace; see Retry-After"
            },
            503: {"description": "Session store or rate limiter is unavailable"},
        }
    ),
    dependencies=[Depends(withhold_response_body)],
)
async def post_invite(
    response: Response,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    rate_limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
    public_base_url: Annotated[str, Depends(get_public_base_url)],
    body: Annotated[CreateInviteRequest | None, Body()] = None,
) -> CreatedInviteResponse:
    created = await create_invite(
        access=access,
        uow=uow,
        limiter=rate_limiter,
        events=events,
        audit=audit,
        public_base_url=public_base_url,
        now=datetime.now(UTC),
    )
    response.headers["Location"] = (
        f"{API_V1_PREFIX}{WORKSPACES_PATH}/{access.workspace_id}/invites/{created.invite.id}"
    )
    return CreatedInviteResponse(**_invite(created.invite).model_dump(), url=created.url)


@router.get(
    "/{workspace_id}/invites",
    response_model=InvitesResponse,
    summary="List active invites of a workspace the current user belongs to",
    responses={
        404: {"description": "No such workspace, or the user is not its member"},
        422: {"description": "Workspace id is not a UUID"},
        503: {"description": "Session store or rate limiter is unavailable"},
    },
)
async def get_invites(
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> InvitesResponse:
    invites = await list_invites(access=access, uow=uow, now=datetime.now(UTC))
    return InvitesResponse(items=[_invite(invite) for invite in invites])


@router.delete(
    "/{workspace_id}/invites/{invite_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Revoke an invite so its link stops working",
    responses=with_idempotency(
        {
            204: {"description": "Invite is revoked, or was already revoked"},
            404: {"description": "No such workspace or invite, or the user is not a member"},
            409: {"description": "Invite has already been used (invite-used)"},
            422: {"description": "Workspace id or invite id is not a UUID"},
            503: {"description": "Session store or rate limiter is unavailable"},
        }
    ),
)
async def delete_invite(
    invite_id: UUID,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> None:
    await revoke_invite(
        access=access, invite_id=invite_id, uow=uow, audit=audit, now=datetime.now(UTC)
    )


@router.delete(
    "/{workspace_id}/members/me",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Leave a workspace",
    responses=with_idempotency(
        {
            204: {"description": "The user has left; their active invites are revoked"},
            404: {"description": "No such workspace, or the user is not its member"},
            409: {"description": "The owner cannot leave the workspace (owner-cannot-leave)"},
            422: {"description": "Workspace id is not a UUID"},
            503: {"description": "Session store or rate limiter is unavailable"},
        }
    ),
)
async def quit_workspace(
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> None:
    await leave_workspace(access=access, uow=uow, audit=audit, now=datetime.now(UTC))


@router.delete(
    "/{workspace_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Remove a member from the workspace",
    responses=with_idempotency(
        {
            204: {"description": "The member is removed; their active invites are revoked"},
            403: {
                "description": "Not the owner (workspace-owner-only), or nickname is not set yet"
            },
            404: {"description": "No such workspace, or no such member in it (member-not-found)"},
            409: {"description": "The owner cannot remove themselves (owner-cannot-leave)"},
            422: {"description": "Workspace id or user id is not a UUID"},
            503: {"description": "Session store or rate limiter is unavailable"},
        }
    ),
)
async def delete_member(
    user_id: UUID,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> None:
    await remove_member(access=access, user_id=user_id, uow=uow, audit=audit, now=datetime.now(UTC))


@router.put(
    "/{workspace_id}/owner",
    response_model=WorkspaceDetailResponse,
    summary="Make another member the owner of the workspace",
    responses=with_idempotency(
        {
            200: {
                "description": "The member is the owner now; role shows the current user's new role"
            },
            403: {
                "description": "Not the owner (workspace-owner-only), or nickname is not set yet"
            },
            404: {"description": "No such workspace, or no such member in it (member-not-found)"},
            422: {"description": "Invalid workspace id or request body"},
            503: {"description": "Session store or rate limiter is unavailable"},
        }
    ),
)
async def put_owner(
    request: TransferOwnershipRequest,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> WorkspaceDetailResponse:
    my_workspace = await transfer_ownership(
        access=access, new_owner_id=request.user_id, uow=uow, audit=audit
    )
    return workspace_detail(my_workspace)


@router.delete(
    "/{workspace_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete the workspace",
    responses=with_idempotency(
        {
            204: {"description": "The workspace is deleted together with its members and invites"},
            403: {
                "description": "Not the owner (workspace-owner-only), or nickname is not set yet"
            },
            404: {"description": "No such workspace, or the user is not its member"},
            422: {"description": "Workspace id is not a UUID"},
            503: {"description": "Session store or rate limiter is unavailable"},
        }
    ),
)
async def remove_workspace(
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> None:
    await delete_workspace(access=access, uow=uow, audit=audit)
