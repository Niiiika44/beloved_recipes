from collections.abc import Sequence
from uuid import UUID

import structlog


class StructlogAuditEvents:
    def __init__(self) -> None:
        self._logger = structlog.get_logger("audit")

    def ingredient_created(self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID) -> None:
        self._logger.info(
            "audit.ingredient_created",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            ingredient_id=str(ingredient_id),
        )

    def ingredient_updated(
        self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID, fields: Sequence[str]
    ) -> None:
        self._logger.info(
            "audit.ingredient_updated",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            ingredient_id=str(ingredient_id),
            fields_updated=fields,
        )

    def ingredient_deleted(self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID) -> None:
        self._logger.info(
            "audit.ingredient_deleted",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            ingredient_id=str(ingredient_id),
        )

    def recipe_created(self, workspace_id: UUID, user_id: UUID, recipe_id: UUID) -> None:
        self._logger.info(
            "audit.recipe_created",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            recipe_id=str(recipe_id),
        )

    def recipe_updated(
        self, workspace_id: UUID, user_id: UUID, recipe_id: UUID, fields: Sequence[str]
    ) -> None:
        self._logger.info(
            "audit.recipe_updated",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            recipe_id=str(recipe_id),
            fields_updated=fields,
        )

    def recipe_deleted(self, workspace_id: UUID, user_id: UUID, recipe_id: UUID) -> None:
        self._logger.info(
            "audit.recipe_deleted",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            recipe_id=str(recipe_id),
        )

    def tag_created(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None:
        self._logger.info(
            "audit.tag_created",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            tag_id=str(tag_id),
        )

    def tag_renamed(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None:
        self._logger.info(
            "audit.tag_renamed",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            tag_id=str(tag_id),
        )

    def tag_deleted(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None:
        self._logger.info(
            "audit.tag_deleted",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            tag_id=str(tag_id),
        )
