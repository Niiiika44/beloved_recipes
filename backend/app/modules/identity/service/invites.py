from collections.abc import Callable, Mapping
from datetime import datetime
from uuid import UUID

from app.core.exceptions import AppError, QuotaExceededError, RateLimitedError
from app.modules.identity.domain.enums import InviteStatus, WorkspaceRole
from app.modules.identity.domain.exceptions import (
    AlreadyInWorkspaceError,
    InvalidSessionError,
    InviteExpiredError,
    InviteNotFoundError,
    InviteRevokedError,
    InviteUsedError,
    WorkspaceNotFoundError,
)
from app.modules.identity.domain.invites import (
    ACTIVE_INVITES_PER_WORKSPACE,
    INVITE_TTL,
    invite_status,
    invite_token_hash,
    is_well_formed_invite_token,
    new_invite_token,
)
from app.modules.identity.domain.limits import INVITE_CREATE_LIMIT, INVITE_REDEEM_IP_LIMIT
from app.modules.identity.domain.workspaces import MEMBERS_PER_WORKSPACE
from app.modules.identity.service.dto import (
    CreatedInviteDTO,
    InviteDTO,
    InvitePreviewDTO,
    InviteRecordDTO,
    InviteRedemptionDTO,
    MyWorkspaceDTO,
    UserDTO,
    WorkspaceAccessDTO,
    WorkspaceDTO,
)
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.ports.rate_limiter import RateLimiter
from app.modules.identity.service.ports.security_events import SecurityEvents
from app.modules.identity.service.ports.unit_of_work import UnitOfWork

INVITE_CREATE_PREFIX = "invite_create:"
INVITE_REDEEM_IP_PREFIX = "invite_redeem_ip:"
UNKNOWN_IP = "unknown"
INVITE_PATH = "/invite"

UNUSABLE: Mapping[InviteStatus, Callable[[], AppError]] = {
    InviteStatus.USED: InviteUsedError,
    InviteStatus.REVOKED: InviteRevokedError,
    InviteStatus.EXPIRED: InviteExpiredError,
}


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


def _rejected(events: SecurityEvents, user_id: UUID | None, reason: str) -> InviteNotFoundError:
    events.invite_rejected(user_id=user_id, reason=reason)
    return InviteNotFoundError()


async def _redeemable_hash(
    redemption: InviteRedemptionDTO,
    limiter: RateLimiter,
    events: SecurityEvents,
    user_id: UUID | None,
) -> bytes:
    retry_after = await limiter.hit(
        INVITE_REDEEM_IP_PREFIX + (redemption.client_ip or UNKNOWN_IP), INVITE_REDEEM_IP_LIMIT
    )
    if retry_after is not None:
        events.rate_limited("invite_redeem", "ip")
        raise RateLimitedError("Invite redemption rate limit exceeded", retry_after)
    if not is_well_formed_invite_token(redemption.token):
        raise _rejected(events, user_id, "malformed")
    return invite_token_hash(redemption.token)


def _ensure_usable(
    record: InviteRecordDTO, now: datetime, events: SecurityEvents, user_id: UUID | None
) -> None:
    status = invite_status(
        used_at=record.used_at,
        revoked_at=record.revoked_at,
        expires_at=record.expires_at,
        now=now,
    )
    if status == InviteStatus.ACTIVE:
        return
    events.invite_rejected(user_id=user_id, reason=status.value)
    raise UNUSABLE[status]()


async def _workspace(uow: UnitOfWork, workspace_id: UUID) -> WorkspaceDTO:
    workspace = await uow.workspaces.get(workspace_id)
    if workspace is None:
        raise WorkspaceNotFoundError()
    return workspace


async def preview_invite(
    redemption: InviteRedemptionDTO,
    uow: UnitOfWork,
    limiter: RateLimiter,
    events: SecurityEvents,
    now: datetime,
) -> InvitePreviewDTO:
    token_hash = await _redeemable_hash(redemption, limiter, events, user_id=None)
    async with uow:
        record = await uow.invites.find_by_token_hash(token_hash)
        if record is None:
            raise _rejected(events, None, "unknown")
        _ensure_usable(record, now, events, user_id=None)
        preview = await uow.invites.get_preview(record.id)
    if preview is None:
        raise InviteNotFoundError()
    return preview


async def accept_invite(
    user: UserDTO,
    redemption: InviteRedemptionDTO,
    uow: UnitOfWork,
    limiter: RateLimiter,
    audit: AuditEvents,
    events: SecurityEvents,
    now: datetime,
    members_quota: int = MEMBERS_PER_WORKSPACE,
) -> MyWorkspaceDTO:
    token_hash = await _redeemable_hash(redemption, limiter, events, user_id=user.id)
    async with uow:
        if await uow.users.get_for_update(user.id) is None:
            raise InvalidSessionError()
        found = await uow.invites.find_by_token_hash(token_hash)
        if found is None or not await uow.workspaces.lock(found.workspace_id):
            raise _rejected(events, user.id, "unknown")
        record = await uow.invites.get_record_for_update(found.workspace_id, found.id)
        if record is None:
            raise _rejected(events, user.id, "unknown")
        current = await uow.memberships.get_by_user(user.id)
        if current is not None:
            if current.workspace_id != record.workspace_id:
                raise AlreadyInWorkspaceError()
            return MyWorkspaceDTO(
                workspace=await _workspace(uow, record.workspace_id), role=current.role
            )
        _ensure_usable(record, now, events, user_id=user.id)
        if await uow.memberships.count(record.workspace_id) >= members_quota:
            raise QuotaExceededError("members", members_quota)
        if not await uow.memberships.add(record.workspace_id, user.id, WorkspaceRole.MEMBER):
            raise AlreadyInWorkspaceError()
        await uow.invites.mark_used(record.id, user.id)
        workspace = await _workspace(uow, record.workspace_id)
        await uow.commit()
    audit.member_joined(workspace_id=workspace.id, user_id=user.id, invite_id=record.id)
    return MyWorkspaceDTO(workspace=workspace, role=WorkspaceRole.MEMBER)
