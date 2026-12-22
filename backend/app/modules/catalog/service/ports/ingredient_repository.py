from collections.abc import Collection
from typing import Protocol
from uuid import UUID

from app.modules.catalog.domain.enums import Unit
from app.modules.catalog.service.dto import IngredientDTO, IngredientMatchDTO


class IngredientRepository(Protocol):
    async def search(
        self, workspace_id: UUID, prefix: str, limit: int
    ) -> list[IngredientMatchDTO]: ...

    async def find_conflict(self, workspace_id: UUID, search_name: str) -> UUID | None: ...

    async def count_local(self, workspace_id: UUID) -> int: ...

    async def create_local(
        self,
        workspace_id: UUID,
        user_id: UUID,
        name: str,
        search_name: str,
        category_id: UUID | None,
        default_unit: Unit | None,
    ) -> UUID: ...

    async def get_local_for_update(
        self, workspace_id: UUID, ingredient_id: UUID
    ) -> IngredientDTO | None: ...

    async def is_global(self, ingredient_id: UUID) -> bool: ...

    async def update_local(
        self,
        ingredient_id: UUID,
        name: str,
        search_name: str,
        category_id: UUID | None,
        default_unit: Unit | None,
    ) -> IngredientDTO: ...

    async def delete_local(self, ingredient_id: UUID) -> None: ...

    async def list_local(self, workspace_id: UUID, limit: int) -> list[IngredientDTO]: ...

    async def find_usable(
        self, workspace_id: UUID, ingredient_ids: Collection[UUID]
    ) -> set[UUID]: ...

    async def is_used(self, ingredient_id: UUID) -> bool: ...
