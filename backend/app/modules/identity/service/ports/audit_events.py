from typing import Protocol
from uuid import UUID


class AuditEvents(Protocol):
    def workspace_created(self, workspace_id: UUID, user_id: UUID) -> None: ...
