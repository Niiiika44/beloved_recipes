from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.infrastructure.models import IngredientCategory
from app.modules.catalog.service.dto import CategoryDTO


class SqlCategoryRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def list_all(self) -> list[CategoryDTO]:
        query = select(IngredientCategory).order_by(
            IngredientCategory.position, IngredientCategory.name.collate("ru-x-icu")
        )
        result = await self._session.execute(query)
        categories = result.scalars()
        return [
            CategoryDTO(id=c.id, name=c.name, parent_id=c.parent_id, position=c.position)
            for c in categories
        ]

    async def exists(self, category_id: UUID) -> bool:
        query = select(IngredientCategory.id).where(IngredientCategory.id == category_id)
        result = await self._session.execute(query)
        return result.scalar_one_or_none() is not None
