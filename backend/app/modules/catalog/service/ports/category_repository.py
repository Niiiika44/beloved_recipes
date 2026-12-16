from typing import Protocol

from app.modules.catalog.service.dto import CategoryDTO


class CategoryRepository(Protocol):
    async def list_all(self) -> list[CategoryDTO]: ...
