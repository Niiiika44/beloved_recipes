from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.infrastructure.models import Membership, Workspace
from app.modules.identity.service.dto import MembershipDTO


class SqlMembershipRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(self, workspace_id: UUID, user_id: UUID, role: WorkspaceRole) -> bool:
        query = (
            insert(Membership)
            .values(workspace_id=workspace_id, user_id=user_id, role=role)
            .on_conflict_do_nothing(index_elements=[Membership.user_id])
            .returning(Membership.user_id)
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none() is not None

    async def get_by_user(self, user_id: UUID) -> MembershipDTO | None:
        query = (
            select(Membership.workspace_id, Membership.role, Workspace.name)
            .join(Workspace, onclause=Workspace.id == Membership.workspace_id)
            .where(Membership.user_id == user_id)
        )
        result = await self._session.execute(query)
        membership = result.one_or_none()
        if membership is None:
            return None
        return MembershipDTO(
            workspace_id=membership.workspace_id,
            workspace_name=membership.name,
            role=membership.role,
        )
