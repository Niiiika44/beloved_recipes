from collections.abc import Sequence
from uuid import UUID

import structlog


class StructlogAuditEvents:
    def __init__(self) -> None:
        self._logger = structlog.get_logger("audit")

    def workspace_created(self, workspace_id: UUID, user_id: UUID) -> None:
        self._logger.info(
            "audit.workspace_created", workspace_id=str(workspace_id), user_id=str(user_id)
        )

    def workspace_updated(self, workspace_id: UUID, user_id: UUID, fields: Sequence[str]) -> None:
        self._logger.info(
            "audit.workspace_updated",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            fields_updated=fields,
        )

    def invite_created(self, workspace_id: UUID, user_id: UUID, invite_id: UUID) -> None:
        self._logger.info(
            "audit.invite_created",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            invite_id=str(invite_id),
        )

    def invite_revoked(self, workspace_id: UUID, user_id: UUID, invite_id: UUID) -> None:
        self._logger.info(
            "audit.invite_revoked",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            invite_id=str(invite_id),
        )

    def member_joined(self, workspace_id: UUID, user_id: UUID, invite_id: UUID) -> None:
        self._logger.info(
            "audit.member_joined",
            workspace_id=str(workspace_id),
            user_id=str(user_id),
            invite_id=str(invite_id),
        )
