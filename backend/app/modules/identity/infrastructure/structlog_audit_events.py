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

    def workspace_created(self, workspace_id: UUID, user_id: UUID) -> None:
        self._record(
            "audit.workspace_created", workspace_id=str(workspace_id), user_id=str(user_id)
        )

    def workspace_updated(self, workspace_id: UUID, user_id: UUID, fields: Sequence[str]) -> None:
        self._record(
            "audit.workspace_updated",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            fields_updated=fields,
        )

    def invite_created(self, workspace_id: UUID, user_id: UUID, invite_id: UUID) -> None:
        self._record(
            "audit.invite_created",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            invite_id=str(invite_id),
        )

    def invite_revoked(self, workspace_id: UUID, user_id: UUID, invite_id: UUID) -> None:
        self._record(
            "audit.invite_revoked",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            invite_id=str(invite_id),
        )

    def member_joined(self, workspace_id: UUID, user_id: UUID, invite_id: UUID) -> None:
        self._record(
            "audit.member_joined",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            invite_id=str(invite_id),
        )

    def member_left(self, workspace_id: UUID, user_id: UUID) -> None:
        self._record("audit.member_left", workspace_id=str(workspace_id), user_id=str(user_id))

    def member_removed(self, workspace_id: UUID, actor_id: UUID, user_id: UUID) -> None:
        self._record(
            "audit.member_removed",
            workspace_id=str(workspace_id),
            actor_id=str(actor_id),
            user_id=str(user_id),
        )

    def ownership_transferred(
        self, workspace_id: UUID, from_user_id: UUID, to_user_id: UUID
    ) -> None:
        self._record(
            "audit.ownership_transferred",
            workspace_id=str(workspace_id),
            from_user_id=str(from_user_id),
            to_user_id=str(to_user_id),
        )

    def workspace_deleted(self, workspace_id: UUID, user_id: UUID) -> None:
        self._record(
            "audit.workspace_deleted", workspace_id=str(workspace_id), user_id=str(user_id)
        )
