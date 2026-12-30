from app.core.exceptions import RateLimitedError, WorkspaceNotFoundError
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.domain.exceptions import (
    AlreadyInWorkspaceError,
    InvalidSessionError,
    WorkspaceOwnerOnlyError,
)
from app.modules.identity.domain.limits import WORKSPACE_CREATE_LIMIT
from app.modules.identity.domain.workspaces import MEMBERS_PER_WORKSPACE, normalize_workspace_name
from app.modules.identity.service.dto import (
    MyWorkspaceDTO,
    NewWorkspaceDTO,
    UserDTO,
    WorkspaceAccessDTO,
    WorkspaceChangesDTO,
    WorkspaceMemberDTO,
)
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.ports.rate_limiter import RateLimiter
from app.modules.identity.service.ports.security_events import SecurityEvents
from app.modules.identity.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.service.workspace_access import existing_workspace, lock_membership

WORKSPACE_CREATE_PREFIX = "workspace_create:"


async def create_workspace(
    user: UserDTO,
    new: NewWorkspaceDTO,
    uow: UnitOfWork,
    limiter: RateLimiter,
    events: SecurityEvents,
    audit: AuditEvents,
) -> MyWorkspaceDTO:
    name = normalize_workspace_name(new.name)
    async with uow:
        if await uow.users.get_for_update(user.id) is None:
            raise InvalidSessionError()
        if await uow.memberships.get_by_user(user.id) is not None:
            raise AlreadyInWorkspaceError()
        retry_after = await limiter.hit(
            WORKSPACE_CREATE_PREFIX + str(user.id), WORKSPACE_CREATE_LIMIT
        )
        if retry_after is not None:
            events.rate_limited("workspace_create", "user")
            raise RateLimitedError("Workspace creation rate limit exceeded", retry_after)
        workspace = await uow.workspaces.create(name, new.theme)
        if not await uow.memberships.add(workspace.id, user.id, WorkspaceRole.OWNER):
            raise AlreadyInWorkspaceError()
        await uow.commit()
    audit.workspace_created(workspace.id, user.id)
    return MyWorkspaceDTO(workspace=workspace, role=WorkspaceRole.OWNER)


async def get_workspace(access: WorkspaceAccessDTO, uow: UnitOfWork) -> MyWorkspaceDTO:
    async with uow:
        workspace = await existing_workspace(access.workspace_id, uow)
    return MyWorkspaceDTO(workspace=workspace, role=access.role)


async def list_members(
    access: WorkspaceAccessDTO, uow: UnitOfWork, members_quota: int = MEMBERS_PER_WORKSPACE
) -> list[WorkspaceMemberDTO]:
    async with uow:
        return await uow.memberships.list_members(access.workspace_id, limit=members_quota + 1)


async def update_workspace(
    access: WorkspaceAccessDTO, changes: WorkspaceChangesDTO, uow: UnitOfWork, audit: AuditEvents
) -> MyWorkspaceDTO:
    name = changes.name
    if changes.name is not None:
        name = normalize_workspace_name(changes.name)
    elif changes.theme is None:
        return await get_workspace(access=access, uow=uow)
    async with uow:
        role = await lock_membership(access, uow)
        current = await existing_workspace(access.workspace_id, uow)
        changed: list[str] = []
        if changes.theme is not None and changes.theme != current.theme:
            changed.append("theme")
        if name is not None and name != current.name:
            changed.append("name")
        if not changed:
            return MyWorkspaceDTO(workspace=current, role=role)
        updated = await uow.workspaces.update(
            access.workspace_id,
            name if "name" in changed else None,
            changes.theme if "theme" in changed else None,
        )
        if updated is None:
            raise WorkspaceNotFoundError()
        await uow.commit()
    audit.workspace_updated(
        workspace_id=access.workspace_id, user_id=access.user_id, fields=changed
    )
    return MyWorkspaceDTO(workspace=updated, role=role)


async def delete_workspace(access: WorkspaceAccessDTO, uow: UnitOfWork, audit: AuditEvents) -> None:
    async with uow:
        actor = await lock_membership(access, uow)
        if actor != WorkspaceRole.OWNER:
            raise WorkspaceOwnerOnlyError()
        await uow.workspaces.delete(access.workspace_id)
        await uow.deleted_workspaces.add(access.workspace_id)
        await uow.commit()
    audit.workspace_deleted(access.workspace_id, access.user_id)
