from app.core.exceptions import WorkspaceNotFoundError
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.service.dto import WorkspaceAccessDTO


async def _hold_membership(access: WorkspaceAccessDTO, uow: UnitOfWork) -> None:
    if not await uow.guard.hold_membership(access.workspace_id, access.user_id):
        raise WorkspaceNotFoundError()


async def lock_workspace(access: WorkspaceAccessDTO, uow: UnitOfWork) -> None:
    if not await uow.guard.lock_workspace(access.workspace_id):
        raise WorkspaceNotFoundError()
    await _hold_membership(access, uow)
