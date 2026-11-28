from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.infrastructure.models import PasswordCredential


class SqlPasswordRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def set_hash(self, user_id: UUID, password_hash: str) -> None:
        query = (
            insert(PasswordCredential)
            .values(user_id=user_id, password_hash=password_hash)
            .on_conflict_do_update(
                index_elements=[PasswordCredential.user_id],
                set_={"password_hash": password_hash, "updated_at": func.now()},
            )
        )
        await self._session.execute(query)

    async def get_hash(self, user_id: UUID) -> str | None:
        query = select(PasswordCredential.password_hash).where(
            PasswordCredential.user_id == user_id
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    async def delete(self, user_id: UUID) -> None:
        query = delete(PasswordCredential).where(PasswordCredential.user_id == user_id)
        await self._session.execute(query)
