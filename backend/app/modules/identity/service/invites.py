from datetime import datetime
from uuid import UUID

from app.core.exceptions import QuotaExceededError, RateLimitedError
from app.modules.identity.domain.enums import InviteStatus
from app.modules.identity.domain.exceptions import (
    InviteNotFoundError,
    InviteUsedError,
    WorkspaceNotFoundError,
)
from app.modules.identity.domain.invites import (
    ACTIVE_INVITES_PER_WORKSPACE,
    INVITE_TTL,
    invite_status,
    invite_token_hash,
    new_invite_token,
)
from app.modules.identity.domain.limits import INVITE_CREATE_LIMIT
from app.modules.identity.domain.workspaces import MEMBERS_PER_WORKSPACE
from app.modules.identity.service.dto import CreatedInviteDTO, InviteDTO, WorkspaceAccessDTO
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.ports.rate_limiter import RateLimiter
from app.modules.identity.service.ports.security_events import SecurityEvents
from app.modules.identity.service.ports.unit_of_work import UnitOfWork

INVITE_CREATE_PREFIX = "invite_create:"
INVITE_PATH = "/invite"


async def _lock_as_member(access: WorkspaceAccessDTO, uow: UnitOfWork) -> None:
    if not await uow.workspaces.lock(access.workspace_id):
        raise WorkspaceNotFoundError()
    if await uow.memberships.get_role(access.workspace_id, access.user_id) is None:
        raise WorkspaceNotFoundError()


async def create_invite(
    access: WorkspaceAccessDTO,
    uow: UnitOfWork,
    limiter: RateLimiter,
    events: SecurityEvents,
    audit: AuditEvents,
    public_base_url: str,
    now: datetime,
    active_quota: int = ACTIVE_INVITES_PER_WORKSPACE,
    members_quota: int = MEMBERS_PER_WORKSPACE,
) -> CreatedInviteDTO:
    retry_after = await limiter.hit(
        INVITE_CREATE_PREFIX + str(access.workspace_id), INVITE_CREATE_LIMIT
    )
    if retry_after is not None:
        events.rate_limited("invite_create", "workspace")
        raise RateLimitedError("Invite creation rate limit exceeded", retry_after)
    async with uow:
        await _lock_as_member(access, uow)
        if await uow.memberships.count(access.workspace_id) >= members_quota:
            raise QuotaExceededError("members", members_quota)
        if await uow.invites.count_active(access.workspace_id, now) >= active_quota:
            raise QuotaExceededError("invites", active_quota)
        token = new_invite_token()
        invite = await uow.invites.create(
            access.workspace_id, access.user_id, invite_token_hash(token), INVITE_TTL
        )
        await uow.commit()
    audit.invite_created(access.workspace_id, access.user_id, invite.id)
    return CreatedInviteDTO(invite=invite, url=f"{public_base_url}{INVITE_PATH}#token={token}")


async def list_invites(
    access: WorkspaceAccessDTO,
    uow: UnitOfWork,
    now: datetime,
    active_quota: int = ACTIVE_INVITES_PER_WORKSPACE,
) -> list[InviteDTO]:
    async with uow:
        return await uow.invites.list_active(access.workspace_id, now, limit=active_quota + 1)


async def revoke_invite(
    access: WorkspaceAccessDTO,
    invite_id: UUID,
    uow: UnitOfWork,
    audit: AuditEvents,
    now: datetime,
) -> None:
    async with uow:
        await _lock_as_member(access, uow)
        record = await uow.invites.get_record_for_update(access.workspace_id, invite_id)
        if record is None:
            raise InviteNotFoundError()
        status = invite_status(
            used_at=record.used_at,
            revoked_at=record.revoked_at,
            expires_at=record.expires_at,
            now=now,
        )
        if status == InviteStatus.USED:
            raise InviteUsedError()
        if status == InviteStatus.REVOKED:
            return
        await uow.invites.mark_revoked(record.id)
        await uow.commit()
    audit.invite_revoked(access.workspace_id, access.user_id, record.id)
