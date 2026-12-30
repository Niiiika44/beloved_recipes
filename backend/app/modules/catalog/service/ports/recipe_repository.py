from collections.abc import Collection
from typing import Protocol
from uuid import UUID

from app.modules.catalog.domain.enums import RecipeSort
from app.modules.catalog.service.dto import (
    RecipeCursorDTO,
    RecipeDTO,
    RecipeFiltersDTO,
    RecipeInputDTO,
    RecipeSummaryDTO,
)


class RecipeRepository(Protocol):
    async def count(self, workspace_id: UUID) -> int: ...

    async def create(
        self, workspace_id: UUID, user_id: UUID, recipe: RecipeInputDTO, search_title: str
    ) -> RecipeDTO: ...

    async def get(self, workspace_id: UUID, recipe_id: UUID) -> RecipeDTO | None: ...

    async def list_page(
        self,
        workspace_id: UUID,
        sort: RecipeSort,
        filters: RecipeFiltersDTO,
        words: tuple[str, ...],
        after: RecipeCursorDTO | None,
        limit: int,
    ) -> list[RecipeSummaryDTO]: ...

    async def replace(
        self, recipe_id: UUID, recipe: RecipeInputDTO, search_title: str
    ) -> RecipeDTO: ...

    async def delete(self, workspace_id: UUID, recipe_id: UUID) -> bool: ...

    async def find_used_images(self, image_ids: Collection[UUID]) -> set[UUID]: ...
