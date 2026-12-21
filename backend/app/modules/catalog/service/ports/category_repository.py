from typing import Protocol
from uuid import UUID

from app.modules.catalog.service.dto import CategoryDTO


class CategoryRepository(Protocol):
    async def list_all(self) -> list[CategoryDTO]: ...

    async def exists(self, category_id: UUID) -> bool: ...
