from collections.abc import Collection
from uuid import UUID

from app.modules.identity.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.service.workspace_deletions import (
    find_unknown_workspaces,
    finish_deletion,
    list_finished_deletions,
    list_unfinished_deletions,
    purge_deletions,
)


class IdentityWorkspaceDeletions:
    def __init__(self, uow: UnitOfWork):
        self._uow = uow

    async def list_unfinished(self, limit: int) -> list[UUID]:
        return await list_unfinished_deletions(limit, self._uow)

    async def list_finished(self) -> list[UUID]:
        return await list_finished_deletions(self._uow)

    async def finish(self, workspace_id: UUID) -> None:
        await finish_deletion(workspace_id, self._uow)

    async def purge(self) -> None:
        await purge_deletions(self._uow)

    async def find_unknown(self, workspace_ids: Collection[UUID]) -> set[UUID]:
        return await find_unknown_workspaces(workspace_ids, self._uow)
