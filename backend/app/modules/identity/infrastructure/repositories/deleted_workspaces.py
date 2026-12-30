from collections.abc import Collection
from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.infrastructure.models import DeletedWorkspace


class SqlDeletedWorkspaceRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(self, workspace_id: UUID) -> None:
        await self._session.execute(insert(DeletedWorkspace).values(workspace_id=workspace_id))

    async def list_unfinished(self, limit: int) -> list[UUID]:
        query = (
            select(DeletedWorkspace.workspace_id)
            .where(DeletedWorkspace.files_deleted_at.is_(None))
            .order_by(DeletedWorkspace.deleted_at)
            .limit(limit)
        )
        return list(await self._session.scalars(query))

    async def list_finished(self) -> list[UUID]:
        query = select(DeletedWorkspace.workspace_id).where(
            DeletedWorkspace.files_deleted_at.is_not(None)
        )
        return list(await self._session.scalars(query))

    async def finish(self, workspace_id: UUID) -> None:
        query = (
            update(DeletedWorkspace)
            .where(DeletedWorkspace.workspace_id == workspace_id)
            .values(files_deleted_at=func.now())
        )
        await self._session.execute(query)

    async def purge_finished(self, older_than: timedelta) -> None:
        query = delete(DeletedWorkspace).where(
            DeletedWorkspace.files_deleted_at < func.now() - older_than
        )
        await self._session.execute(query)

    async def find(self, workspace_ids: Collection[UUID]) -> set[UUID]:
        query = select(DeletedWorkspace.workspace_id).where(
            DeletedWorkspace.workspace_id.in_(workspace_ids)
        )
        return set(await self._session.scalars(query))
