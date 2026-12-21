from sqlalchemy.ext.asyncio import AsyncSession

from app.core.uow import SqlAlchemyUnitOfWorkBase
from app.modules.catalog.infrastructure.repositories.ingredient_categories import (
    SqlCategoryRepository,
)
from app.modules.catalog.infrastructure.repositories.ingredients import SqlIngredientRepository
from app.modules.catalog.service.ports.category_repository import CategoryRepository
from app.modules.catalog.service.ports.ingredient_repository import IngredientRepository


class SqlAlchemyCatalogUnitOfWork(SqlAlchemyUnitOfWorkBase):
    categories: CategoryRepository
    ingredients: IngredientRepository

    def _bind(self, session: AsyncSession) -> None:
        self.categories = SqlCategoryRepository(session)
        self.ingredients = SqlIngredientRepository(session)
