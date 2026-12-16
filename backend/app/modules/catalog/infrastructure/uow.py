from sqlalchemy.ext.asyncio import AsyncSession

from app.core.uow import SqlAlchemyUnitOfWorkBase
from app.modules.catalog.infrastructure.repositories.ingredient_categories import (
    SqlCategoryRepository,
)
from app.modules.catalog.service.ports.category_repository import CategoryRepository


class SqlAlchemyCatalogUnitOfWork(SqlAlchemyUnitOfWorkBase):
    categories: CategoryRepository

    def _bind(self, session: AsyncSession) -> None:
        self.categories = SqlCategoryRepository(session)
