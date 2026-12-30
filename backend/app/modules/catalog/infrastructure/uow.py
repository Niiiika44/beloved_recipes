from sqlalchemy.ext.asyncio import AsyncSession

from app.core.uow import SqlAlchemyUnitOfWorkBase
from app.modules.catalog.infrastructure.repositories.images import SqlImageRepository
from app.modules.catalog.infrastructure.repositories.ingredient_categories import (
    SqlCategoryRepository,
)
from app.modules.catalog.infrastructure.repositories.ingredients import SqlIngredientRepository
from app.modules.catalog.infrastructure.repositories.recipes import SqlRecipeRepository
from app.modules.catalog.infrastructure.repositories.tags import SqlTagRepository
from app.modules.catalog.infrastructure.workspace_guard import SqlWorkspaceGuard
from app.modules.catalog.service.ports.category_repository import CategoryRepository
from app.modules.catalog.service.ports.image_repository import ImageRepository
from app.modules.catalog.service.ports.ingredient_repository import IngredientRepository
from app.modules.catalog.service.ports.recipe_repository import RecipeRepository
from app.modules.catalog.service.ports.tag_repository import TagRepository
from app.modules.catalog.service.ports.workspace_guard import WorkspaceGuard


class SqlAlchemyCatalogUnitOfWork(SqlAlchemyUnitOfWorkBase):
    categories: CategoryRepository
    images: ImageRepository
    ingredients: IngredientRepository
    recipes: RecipeRepository
    tags: TagRepository
    guard: WorkspaceGuard

    def _bind(self, session: AsyncSession) -> None:
        self.categories = SqlCategoryRepository(session)
        self.images = SqlImageRepository(session)
        self.ingredients = SqlIngredientRepository(session)
        self.recipes = SqlRecipeRepository(session)
        self.tags = SqlTagRepository(session)
        self.guard = SqlWorkspaceGuard(session)
