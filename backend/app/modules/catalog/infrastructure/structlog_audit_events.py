from collections.abc import Sequence
from uuid import UUID

import structlog

from app.core.metrics import AUDIT_EVENTS


class StructlogAuditEvents:
    def __init__(self) -> None:
        self._logger = structlog.get_logger("audit")

    def _record(self, event: str, **fields: object) -> None:
        AUDIT_EVENTS.labels(event.removeprefix("audit.")).inc()
        self._logger.info(event, **fields)

    def ingredient_created(self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID) -> None:
        self._record(
            "audit.ingredient_created",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            ingredient_id=str(ingredient_id),
        )

    def ingredient_updated(
        self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID, fields: Sequence[str]
    ) -> None:
        self._record(
            "audit.ingredient_updated",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            ingredient_id=str(ingredient_id),
            fields_updated=fields,
        )

    def ingredient_deleted(self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID) -> None:
        self._record(
            "audit.ingredient_deleted",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            ingredient_id=str(ingredient_id),
        )

    def recipe_created(self, workspace_id: UUID, user_id: UUID, recipe_id: UUID) -> None:
        self._record(
            "audit.recipe_created",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            recipe_id=str(recipe_id),
        )

    def recipe_updated(
        self, workspace_id: UUID, user_id: UUID, recipe_id: UUID, fields: Sequence[str]
    ) -> None:
        self._record(
            "audit.recipe_updated",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            recipe_id=str(recipe_id),
            fields_updated=fields,
        )

    def recipe_deleted(self, workspace_id: UUID, user_id: UUID, recipe_id: UUID) -> None:
        self._record(
            "audit.recipe_deleted",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            recipe_id=str(recipe_id),
        )

    def image_upload_requested(self, workspace_id: UUID, user_id: UUID, image_id: UUID) -> None:
        self._record(
            "audit.image_upload_requested",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            image_id=str(image_id),
        )

    def image_processed(
        self, workspace_id: UUID, image_id: UUID, width: int, height: int, size: int
    ) -> None:
        self._record(
            "audit.image_processed",
            workspace_id=str(workspace_id),
            image_id=str(image_id),
            width=width,
            height=height,
            stored_bytes=size,
        )

    def image_rejected(self, workspace_id: UUID, image_id: UUID, reason: str) -> None:
        self._record(
            "audit.image_rejected",
            workspace_id=str(workspace_id),
            image_id=str(image_id),
            reason=reason,
        )

    def tag_created(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None:
        self._record(
            "audit.tag_created",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            tag_id=str(tag_id),
        )

    def tag_renamed(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None:
        self._record(
            "audit.tag_renamed",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            tag_id=str(tag_id),
        )

    def tag_deleted(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None:
        self._record(
            "audit.tag_deleted",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            tag_id=str(tag_id),
        )
