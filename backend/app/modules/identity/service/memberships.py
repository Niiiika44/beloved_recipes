from datetime import datetime
from uuid import UUID

from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.domain.exceptions import (
    MemberNotFoundError,
    OwnerCannotLeaveError,
    WorkspaceOwnerOnlyError,
)
from app.modules.identity.service.dto import MyWorkspaceDTO, WorkspaceAccessDTO
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.service.workspace_access import existing_workspace, lock_membership


async def leave_workspace(
    access: WorkspaceAccessDTO, uow: UnitOfWork, audit: AuditEvents, now: datetime
) -> None:
    async with uow:
        role = await lock_membership(access, uow)
        if role == WorkspaceRole.OWNER:
            raise OwnerCannotLeaveError()
        await uow.memberships.remove(access.workspace_id, access.user_id)
        revoked = await uow.invites.revoke_created_by(access.workspace_id, access.user_id, now)
        await uow.commit()
    audit.member_left(access.workspace_id, access.user_id)
    for revoked_id in revoked:
        audit.invite_revoked(access.workspace_id, access.user_id, revoked_id)


async def remove_member(
    access: WorkspaceAccessDTO, user_id: UUID, uow: UnitOfWork, audit: AuditEvents, now: datetime
) -> None:
    if access.user_id == user_id:
        await leave_workspace(access, uow, audit, now)
        return
    async with uow:
        role = await lock_membership(access, uow)
        if role != WorkspaceRole.OWNER:
            raise WorkspaceOwnerOnlyError()
        user_role = await uow.memberships.get_role(access.workspace_id, user_id)
        if user_role is None:
            raise MemberNotFoundError()
        await uow.memberships.remove(access.workspace_id, user_id)
        revoked = await uow.invites.revoke_created_by(access.workspace_id, user_id, now)
        await uow.commit()
    audit.member_removed(access.workspace_id, actor_id=access.user_id, user_id=user_id)
    for revoked_id in revoked:
        audit.invite_revoked(access.workspace_id, access.user_id, revoked_id)


async def transfer_ownership(
    access: WorkspaceAccessDTO, new_owner_id: UUID, uow: UnitOfWork, audit: AuditEvents
) -> MyWorkspaceDTO:
    async with uow:
        actor = await lock_membership(access, uow)
        if actor != WorkspaceRole.OWNER:
            raise WorkspaceOwnerOnlyError()
        workspace = await existing_workspace(access.workspace_id, uow)
        if new_owner_id == access.user_id:
            return MyWorkspaceDTO(workspace=workspace, role=WorkspaceRole.OWNER)
        user_role = await uow.memberships.get_role(access.workspace_id, new_owner_id)
        if user_role is None:
            raise MemberNotFoundError()
        await uow.memberships.set_role(access.workspace_id, access.user_id, WorkspaceRole.MEMBER)
        await uow.memberships.set_role(access.workspace_id, new_owner_id, WorkspaceRole.OWNER)
        await uow.commit()
    audit.ownership_transferred(
        access.workspace_id, from_user_id=access.user_id, to_user_id=new_owner_id
    )
    return MyWorkspaceDTO(workspace=workspace, role=WorkspaceRole.MEMBER)
