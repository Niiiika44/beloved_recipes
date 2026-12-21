from typing import Protocol
from uuid import UUID

from app.modules.catalog.service.dto import IngredientMatchDTO


class IngredientRepository(Protocol):
    async def search(
        self, workspace_id: UUID, prefix: str, limit: int
    ) -> list[IngredientMatchDTO]: ...
