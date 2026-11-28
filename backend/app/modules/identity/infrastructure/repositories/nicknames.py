from collections.abc import Collection
from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.infrastructure.models import ReleasedNickname, User
from app.modules.identity.service.dto import ReleasedNicknameDTO

NICKNAME_LOCK_SPACE = 1


class SqlNicknameRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def lock(self, nicknames: Collection[str]) -> None:
        if not nicknames:
            return
        query_nicknames = select(*(func.hashtext(n) for n in nicknames))
        result = await self._session.execute(query_nicknames)
        for key in sorted(result.one()):
            query = select(func.pg_advisory_xact_lock(NICKNAME_LOCK_SPACE, key))
            await self._session.execute(query)

    async def get_owner(self, nickname: str) -> UUID | None:
        query = select(User.id).where(User.nickname == nickname)
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    async def get_release(self, nickname: str) -> ReleasedNicknameDTO | None:
        query = select(ReleasedNickname).where(ReleasedNickname.nickname == nickname)
        result = await self._session.execute(query)
        released_nickname = result.scalar_one_or_none()
        if released_nickname is None:
            return None
        return ReleasedNicknameDTO(
            released_by=released_nickname.released_by, released_at=released_nickname.released_at
        )

    async def change(self, user_id: UUID, current: str | None, new: str) -> None:
        query_user_update = update(User).where(User.id == user_id).values(nickname=new)
        await self._session.execute(query_user_update)
        query_quarantine = delete(ReleasedNickname).where(ReleasedNickname.nickname == new)
        await self._session.execute(query_quarantine)
        if current is None:
            return
        query_quarantine_update = (
            insert(ReleasedNickname)
            .values(
                nickname=current,
                released_by=user_id,
                released_at=func.now(),
            )
            .on_conflict_do_update(
                index_elements=["nickname"],
                set_={"released_at": func.now(), "released_by": user_id},
            )
        )
        await self._session.execute(query_quarantine_update)

    async def purge_released(self, older_than: timedelta) -> None:
        query = delete(ReleasedNickname).where(
            ReleasedNickname.released_at < func.now() - older_than
        )
        await self._session.execute(query)
