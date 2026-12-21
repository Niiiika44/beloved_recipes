from collections.abc import Sequence
from types import TracebackType
from typing import Self
from uuid import UUID

from app.modules.catalog.service.dto import CategoryDTO, IngredientMatchDTO
from app.modules.catalog.service.ports.category_repository import CategoryRepository
from app.modules.catalog.service.ports.ingredient_repository import IngredientRepository


class FakeCategories:
    async def list_all(self) -> list[CategoryDTO]:
        return []


class FakeIngredients:
    def __init__(self, matches: Sequence[IngredientMatchDTO] = ()) -> None:
        self.matches = list(matches)
        self.searches: list[tuple[UUID, str, int]] = []

    async def search(self, workspace_id: UUID, prefix: str, limit: int) -> list[IngredientMatchDTO]:
        self.searches.append((workspace_id, prefix, limit))
        return list(self.matches)


class FakeCatalogUnitOfWork:
    def __init__(self, ingredients: FakeIngredients) -> None:
        self.categories: CategoryRepository = FakeCategories()
        self.ingredients: IngredientRepository = ingredients

    async def commit(self) -> None:
        raise AssertionError("search must not write")

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        return None
