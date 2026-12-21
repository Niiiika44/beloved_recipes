from types import TracebackType
from typing import Protocol, Self

from app.modules.catalog.service.ports.category_repository import CategoryRepository
from app.modules.catalog.service.ports.ingredient_repository import IngredientRepository


class UnitOfWork(Protocol):
    categories: CategoryRepository
    ingredients: IngredientRepository

    async def commit(self) -> None: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None: ...
