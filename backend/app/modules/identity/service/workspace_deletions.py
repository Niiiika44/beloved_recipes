from collections.abc import Collection
from uuid import UUID

from app.modules.identity.domain.workspaces import DELETED_WORKSPACE_RETENTION
from app.modules.identity.service.ports.unit_of_work import UnitOfWork


async def list_unfinished_deletions(limit: int, uow: UnitOfWork) -> list[UUID]:
    async with uow:
        return await uow.deleted_workspaces.list_unfinished(limit)


async def list_finished_deletions(uow: UnitOfWork) -> list[UUID]:
    async with uow:
        return await uow.deleted_workspaces.list_finished()


async def finish_deletion(workspace_id: UUID, uow: UnitOfWork) -> None:
    async with uow:
        await uow.deleted_workspaces.finish(workspace_id)
        await uow.commit()


async def purge_deletions(uow: UnitOfWork) -> None:
    async with uow:
        await uow.deleted_workspaces.purge_finished(older_than=DELETED_WORKSPACE_RETENTION)
        await uow.commit()


async def find_unknown_workspaces(workspace_ids: Collection[UUID], uow: UnitOfWork) -> set[UUID]:
    async with uow:
        living = await uow.workspaces.find(workspace_ids)
        deleted = await uow.deleted_workspaces.find(workspace_ids)
    return set(workspace_ids) - living - deleted
