from uuid import UUID

from app.modules.identity.domain.exceptions import WorkspaceNotFoundError
from app.modules.identity.service.dto import UserDTO, WorkspaceAccessDTO
from app.modules.identity.service.ports.unit_of_work import UnitOfWork


async def resolve_access(user: UserDTO, workspace_id: UUID, uow: UnitOfWork) -> WorkspaceAccessDTO:
    async with uow:
        role = await uow.memberships.get_role(workspace_id, user.id)
    if role is None:
        raise WorkspaceNotFoundError()
    return WorkspaceAccessDTO(workspace_id=workspace_id, user_id=user.id, role=role)
