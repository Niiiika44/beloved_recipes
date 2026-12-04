from uuid import UUID

from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.domain.exceptions import WorkspaceNotFoundError
from app.modules.identity.service.dto import UserDTO, WorkspaceAccessDTO, WorkspaceDTO
from app.modules.identity.service.ports.unit_of_work import UnitOfWork


async def resolve_access(user: UserDTO, workspace_id: UUID, uow: UnitOfWork) -> WorkspaceAccessDTO:
    async with uow:
        role = await uow.memberships.get_role(workspace_id, user.id)
    if role is None:
        raise WorkspaceNotFoundError()
    return WorkspaceAccessDTO(workspace_id=workspace_id, user_id=user.id, role=role)


async def lock_membership(access: WorkspaceAccessDTO, uow: UnitOfWork) -> WorkspaceRole:
    if not await uow.workspaces.lock(access.workspace_id):
        raise WorkspaceNotFoundError()
    role = await uow.memberships.get_role(access.workspace_id, access.user_id)
    if role is None:
        raise WorkspaceNotFoundError()
    return role


async def existing_workspace(workspace_id: UUID, uow: UnitOfWork) -> WorkspaceDTO:
    workspace = await uow.workspaces.get(workspace_id)
    if workspace is None:
        raise WorkspaceNotFoundError()
    return workspace
