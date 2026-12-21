from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.infrastructure.models import Membership, Workspace


class SqlWorkspaceGuard:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def lock_workspace(self, workspace_id: UUID) -> bool:
        query = (
            select(Workspace.id).where(Workspace.id == workspace_id).with_for_update(key_share=True)
        )
        result = await self._session.execute(query)
        workspace = result.scalar_one_or_none()
        return workspace is not None

    async def hold_membership(self, workspace_id: UUID, user_id: UUID) -> bool:
        query = (
            select(Membership.user_id)
            .where(Membership.user_id == user_id, Membership.workspace_id == workspace_id)
            .with_for_update(read=True, key_share=True)
        )
        result = await self._session.execute(query)
        membership = result.scalar_one_or_none()
        return membership is not None
