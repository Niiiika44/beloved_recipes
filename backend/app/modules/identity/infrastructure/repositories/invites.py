from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Row, Select, delete, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.infrastructure.models import Invite, Membership, User, Workspace
from app.modules.identity.service.dto import (
    InviteAuthorDTO,
    InviteDTO,
    InvitePreviewDTO,
    InviteRecordDTO,
)


class SqlInviteRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    def _select(self) -> Select[Any]:
        return select(
            Invite.id,
            Invite.created_by,
            Invite.created_at,
            Invite.expires_at,
            User.nickname,
            User.display_name,
        ).outerjoin(User, onclause=User.id == Invite.created_by)

    def _to_dto(self, row: Row[Any]) -> InviteDTO:
        author = None
        if row.created_by is not None:
            author = InviteAuthorDTO(nickname=row.nickname, display_name=row.display_name)
        return InviteDTO(
            id=row.id, created_by=author, created_at=row.created_at, expires_at=row.expires_at
        )

    def _active(self, workspace_id: UUID, now: datetime) -> Sequence[ColumnElement[bool]]:
        return (
            Invite.workspace_id == workspace_id,
            Invite.used_at.is_(None),
            Invite.revoked_at.is_(None),
            Invite.expires_at > now,
        )

    async def create(
        self, workspace_id: UUID, created_by: UUID, token_hash: bytes, ttl: timedelta
    ) -> InviteDTO:
        query = (
            insert(Invite)
            .values(
                workspace_id=workspace_id,
                created_by=created_by,
                token_hash=token_hash,
                expires_at=func.now() + ttl,
            )
            .returning(Invite.id)
        )
        invite_id = (await self._session.execute(query)).scalar_one()
        result = await self._session.execute(self._select().where(Invite.id == invite_id))
        return self._to_dto(result.one())

    async def count_active(self, workspace_id: UUID, now: datetime) -> int:
        query = select(func.count()).select_from(Invite).where(*self._active(workspace_id, now))
        result = await self._session.execute(query)
        return result.scalar_one()

    async def list_active(self, workspace_id: UUID, now: datetime, limit: int) -> list[InviteDTO]:
        query = (
            self._select()
            .where(*self._active(workspace_id, now))
            .order_by(Invite.created_at.desc(), Invite.id.desc())
            .limit(limit)
        )
        result = await self._session.execute(query)
        return [self._to_dto(row) for row in result]

    async def get_record_for_update(
        self, workspace_id: UUID, invite_id: UUID
    ) -> InviteRecordDTO | None:
        query = (
            select(Invite.id, Invite.used_at, Invite.revoked_at, Invite.expires_at)
            .where(Invite.id == invite_id, Invite.workspace_id == workspace_id)
            .with_for_update()
        )
        result = await self._session.execute(query)
        row = result.one_or_none()
        if row is None:
            return None
        return InviteRecordDTO(
            id=row.id,
            workspace_id=workspace_id,
            used_at=row.used_at,
            revoked_at=row.revoked_at,
            expires_at=row.expires_at,
        )

    async def mark_revoked(self, invite_id: UUID) -> None:
        query = (
            update(Invite)
            .where(Invite.id == invite_id)
            .values(revoked_at=func.now(), updated_at=func.now())
        )
        await self._session.execute(query)

    async def find_by_token_hash(self, token_hash: bytes) -> InviteRecordDTO | None:
        query = select(
            Invite.id, Invite.workspace_id, Invite.used_at, Invite.revoked_at, Invite.expires_at
        ).where(Invite.token_hash == token_hash)
        result = await self._session.execute(query)
        row = result.one_or_none()
        if row is None:
            return None
        return InviteRecordDTO(
            id=row.id,
            workspace_id=row.workspace_id,
            used_at=row.used_at,
            revoked_at=row.revoked_at,
            expires_at=row.expires_at,
        )

    async def get_preview(self, invite_id: UUID) -> InvitePreviewDTO | None:
        member_count = (
            select(func.count())
            .select_from(Membership)
            .where(Membership.workspace_id == Invite.workspace_id)
            .scalar_subquery()
            .label("member_count")
        )
        query = (
            select(
                Workspace.name,
                member_count,
                Invite.created_by,
                Invite.expires_at,
                User.nickname,
                User.display_name,
            )
            .select_from(Invite)
            .join(Workspace, onclause=Workspace.id == Invite.workspace_id)
            .outerjoin(User, onclause=User.id == Invite.created_by)
            .where(Invite.id == invite_id)
        )
        result = await self._session.execute(query)
        row = result.one_or_none()
        if row is None:
            return None
        inviter = None
        if row.created_by is not None:
            inviter = InviteAuthorDTO(nickname=row.nickname, display_name=row.display_name)
        return InvitePreviewDTO(
            workspace_name=row.name,
            member_count=row.member_count,
            inviter=inviter,
            expires_at=row.expires_at,
        )

    async def mark_used(self, invite_id: UUID, user_id: UUID) -> None:
        query = (
            update(Invite)
            .where(Invite.id == invite_id)
            .values(used_at=func.now(), updated_at=func.now(), used_by=user_id)
        )
        await self._session.execute(query)

    async def purge(self, older_than: timedelta) -> None:
        query = delete(Invite).where(
            or_(
                Invite.used_at < func.now() - older_than,
                Invite.revoked_at < func.now() - older_than,
                Invite.expires_at < func.now() - older_than,
            )
        )
        await self._session.execute(query)

    async def revoke_created_by(
        self, workspace_id: UUID, user_id: UUID, now: datetime
    ) -> list[UUID]:
        query = (
            update(Invite)
            .where(Invite.created_by == user_id, *self._active(workspace_id, now))
            .values(revoked_at=func.now(), updated_at=func.now())
            .returning(Invite.id)
        )
        result = await self._session.execute(query)
        return list(result.scalars())
