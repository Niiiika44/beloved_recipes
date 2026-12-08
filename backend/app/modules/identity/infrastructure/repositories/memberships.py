from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.infrastructure.models import Membership, User, Workspace
from app.modules.identity.service.dto import MembershipDTO, WorkspaceMemberDTO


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

    async def get_role(self, workspace_id: UUID, user_id: UUID) -> WorkspaceRole | None:
        query = select(Membership.role).where(
            Membership.user_id == user_id, Membership.workspace_id == workspace_id
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    async def list_members(self, workspace_id: UUID, limit: int) -> list[WorkspaceMemberDTO]:
        query = (
            select(
                Membership.user_id,
                Membership.role,
                Membership.joined_at,
                User.nickname,
                User.display_name,
                User.avatar_url,
            )
            .join(User, onclause=User.id == Membership.user_id)
            .where(Membership.workspace_id == workspace_id)
            .order_by(Membership.joined_at, Membership.user_id)
            .limit(limit)
        )
        result = await self._session.execute(query)
        return [
            WorkspaceMemberDTO(
                user_id=row.user_id,
                nickname=row.nickname,
                display_name=row.display_name,
                avatar_url=row.avatar_url,
                role=row.role,
                joined_at=row.joined_at,
            )
            for row in result
        ]

    async def count(self, workspace_id: UUID) -> int:
        query = (
            select(func.count())
            .select_from(Membership)
            .where(Membership.workspace_id == workspace_id)
        )
        result = await self._session.execute(query)
        return result.scalar_one()

    async def remove(self, workspace_id: UUID, user_id: UUID) -> None:
        query = delete(Membership).where(
            Membership.workspace_id == workspace_id, Membership.user_id == user_id
        )
        await self._session.execute(query)

    async def set_role(self, workspace_id: UUID, user_id: UUID, role: WorkspaceRole) -> None:
        query = (
            update(Membership)
            .where(Membership.workspace_id == workspace_id, Membership.user_id == user_id)
            .values(role=role)
        )
        await self._session.execute(query)
