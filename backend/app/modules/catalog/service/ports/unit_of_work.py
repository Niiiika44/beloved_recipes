from types import TracebackType
from typing import Protocol, Self

from app.modules.catalog.service.ports.category_repository import CategoryRepository
from app.modules.catalog.service.ports.image_repository import ImageRepository
from app.modules.catalog.service.ports.ingredient_repository import IngredientRepository
from app.modules.catalog.service.ports.recipe_repository import RecipeRepository
from app.modules.catalog.service.ports.tag_repository import TagRepository
from app.modules.catalog.service.ports.workspace_guard import WorkspaceGuard


class UnitOfWork(Protocol):
    categories: CategoryRepository
    images: ImageRepository
    ingredients: IngredientRepository
    recipes: RecipeRepository
    tags: TagRepository
    guard: WorkspaceGuard

    async def commit(self) -> None: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None: ...
