from types import TracebackType
from typing import Protocol, Self

from app.modules.catalog.service.ports.category_repository import CategoryRepository


class UnitOfWork(Protocol):
    categories: CategoryRepository

    async def commit(self) -> None: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None: ...
