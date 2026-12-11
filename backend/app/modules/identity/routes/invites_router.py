from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.idempotency import with_idempotency
from app.api.paths import INVITES_PATH
from app.modules.identity.routes.dependencies import (
    get_audit_events,
    get_idempotent_uow,
    get_rate_limiter,
    get_security_events,
    get_uow,
    require_nickname,
)
from app.modules.identity.routes.schemas.invites import InvitePreviewResponse, InviteTokenRequest
from app.modules.identity.routes.schemas.workspaces import (
    WorkspaceDetailResponse,
    workspace_detail,
)
from app.modules.identity.service.dto import InviteRedemptionDTO, UserDTO
from app.modules.identity.service.invites import accept_invite, preview_invite
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.ports.rate_limiter import RateLimiter
from app.modules.identity.service.ports.security_events import SecurityEvents
from app.modules.identity.service.ports.unit_of_work import UnitOfWork

router = APIRouter(prefix=INVITES_PATH, tags=["invites"])


def _redemption(body: InviteTokenRequest, request: Request) -> InviteRedemptionDTO:
    client_ip = request.client.host if request.client else None
    return InviteRedemptionDTO(token=body.token, client_ip=client_ip)


@router.post(
    "/preview",
    response_model=InvitePreviewResponse,
    summary="Show where an invite link leads, without signing in",
    responses={
        404: {"description": "Unknown or malformed invite token"},
        409: {"description": "Invite has already been used (invite-used)"},
        422: {
            "description": "Invite is expired or revoked (invite-expired, invite-revoked),"
            " or the request body is invalid"
        },
        429: {"description": "Too many invite attempts from this address; see Retry-After"},
        503: {"description": "Rate limiter or database is unavailable"},
    },
)
async def post_invite_preview(
    body: InviteTokenRequest,
    request: Request,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    rate_limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
) -> InvitePreviewResponse:
    preview = await preview_invite(
        redemption=_redemption(body, request),
        uow=uow,
        limiter=rate_limiter,
        events=events,
        now=datetime.now(UTC),
    )
    return InvitePreviewResponse.model_validate(preview, from_attributes=True)


@router.post(
    "/accept",
    response_model=WorkspaceDetailResponse,
    summary="Join the workspace an invite link leads to",
    responses=with_idempotency(
        {
            401: {"description": "Missing, expired or invalid session"},
            403: {"description": "Nickname is not set yet"},
            404: {"description": "Unknown or malformed invite token"},
            409: {
                "description": "Already in another workspace, invite already used, or no free seats"
                " (already-in-workspace, invite-used, quota-exceeded)"
            },
            422: {
                "description": "Invite is expired or revoked (invite-expired, invite-revoked),"
                " or the request body is invalid"
            },
            429: {
                "description": "Too many invite attempts from this address, or too many requests"
                " from this user; see Retry-After"
            },
            503: {"description": "Session store, rate limiter or database is unavailable"},
        }
    ),
)
async def post_invite_accept(
    body: InviteTokenRequest,
    request: Request,
    current_user: Annotated[UserDTO, Depends(require_nickname)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    rate_limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
) -> WorkspaceDetailResponse:
    joined = await accept_invite(
        user=current_user,
        redemption=_redemption(body, request),
        uow=uow,
        limiter=rate_limiter,
        audit=audit,
        events=events,
        now=datetime.now(UTC),
    )
    return workspace_detail(joined)
