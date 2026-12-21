from typing import Protocol
from uuid import UUID


class WorkspaceGuard(Protocol):
    async def lock_workspace(self, workspace_id: UUID) -> bool: ...

    async def hold_membership(self, workspace_id: UUID, user_id: UUID) -> bool: ...
