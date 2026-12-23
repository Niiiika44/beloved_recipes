from collections.abc import Sequence
from typing import Protocol
from uuid import UUID


class AuditEvents(Protocol):
    def ingredient_created(
        self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID
    ) -> None: ...

    def ingredient_updated(
        self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID, fields: Sequence[str]
    ) -> None: ...

    def ingredient_deleted(
        self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID
    ) -> None: ...

    def recipe_created(self, workspace_id: UUID, user_id: UUID, recipe_id: UUID) -> None: ...

    def recipe_updated(
        self, workspace_id: UUID, user_id: UUID, recipe_id: UUID, fields: Sequence[str]
    ) -> None: ...

    def recipe_deleted(self, workspace_id: UUID, user_id: UUID, recipe_id: UUID) -> None: ...

    def tag_created(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None: ...

    def tag_renamed(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None: ...

    def tag_deleted(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None: ...
