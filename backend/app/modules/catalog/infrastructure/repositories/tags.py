from collections.abc import Collection
from typing import Any
from uuid import UUID

from sqlalchemy import Row, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.infrastructure.models import RecipeTag, Tag
from app.modules.catalog.service.dto import TagDTO, TagUsageDTO


class SqlTagRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    def _to_dto(self, source: Tag | Row[Any]) -> TagDTO:
        return TagDTO(id=source.id, name=source.name)

    def _to_usage(self, row: Row[Any]) -> TagUsageDTO:
        return TagUsageDTO(tag=self._to_dto(row), recipe_count=row.recipe_count)

    async def count(self, workspace_id: UUID) -> int:
        query = select(func.count()).select_from(Tag).where(Tag.workspace_id == workspace_id)
        total = await self._session.scalar(query)
        return total or 0

    async def find_by_key(self, workspace_id: UUID, search_name: str) -> UUID | None:
        query = select(Tag.id).where(
            Tag.workspace_id == workspace_id, Tag.search_name == search_name
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    async def create(
        self, workspace_id: UUID, user_id: UUID, name: str, search_name: str
    ) -> TagDTO:
        query = (
            insert(Tag)
            .values(
                workspace_id=workspace_id,
                name=name,
                search_name=search_name,
                created_by=user_id,
                created_at=func.now(),
                updated_at=func.now(),
            )
            .returning(Tag.id, Tag.name)
        )
        result = await self._session.execute(query)
        tag = result.one()
        return self._to_dto(tag)

    async def get(self, workspace_id: UUID, tag_id: UUID) -> TagDTO | None:
        query = select(Tag).where(Tag.id == tag_id, Tag.workspace_id == workspace_id)
        result = await self._session.execute(query)
        tag = result.scalar_one_or_none()
        if tag is None:
            return None
        return self._to_dto(tag)

    async def rename(self, tag_id: UUID, name: str, search_name: str) -> TagDTO:
        query = (
            update(Tag)
            .where(Tag.id == tag_id)
            .values(
                name=name,
                search_name=search_name,
                updated_at=func.now(),
            )
            .returning(Tag.id, Tag.name)
        )
        result = await self._session.execute(query)
        tag = result.one()
        return self._to_dto(tag)

    async def delete(self, workspace_id: UUID, tag_id: UUID) -> bool:
        query = (
            delete(Tag).where(Tag.id == tag_id, Tag.workspace_id == workspace_id).returning(Tag.id)
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none() is not None

    async def list_all(self, workspace_id: UUID, limit: int) -> list[TagUsageDTO]:
        query = (
            select(Tag.id, Tag.name, func.count(RecipeTag.recipe_id).label("recipe_count"))
            .outerjoin(RecipeTag, onclause=Tag.id == RecipeTag.tag_id)
            .where(Tag.workspace_id == workspace_id)
            .group_by(Tag.id)
            .order_by(Tag.name.collate("ru-x-icu"), Tag.id)
            .limit(limit)
        )
        result = await self._session.execute(query)
        return [self._to_usage(row) for row in result]

    async def find_existing(self, workspace_id: UUID, tag_ids: Collection[UUID]) -> set[UUID]:
        query = select(Tag.id).where(Tag.workspace_id == workspace_id, Tag.id.in_(tag_ids))
        result = await self._session.execute(query)
        return set(result.scalars())
