from collections.abc import Sequence
from typing import Protocol
from uuid import UUID


class AuditEvents(Protocol):
    def workspace_created(self, workspace_id: UUID, user_id: UUID) -> None: ...

    def workspace_updated(
        self, workspace_id: UUID, user_id: UUID, fields: Sequence[str]
    ) -> None: ...

    def invite_created(self, workspace_id: UUID, user_id: UUID, invite_id: UUID) -> None: ...

    def invite_revoked(self, workspace_id: UUID, user_id: UUID, invite_id: UUID) -> None: ...

    def member_joined(self, workspace_id: UUID, user_id: UUID, invite_id: UUID) -> None: ...
