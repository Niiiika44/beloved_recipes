from typing import Protocol
from uuid import UUID

from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.service.dto import MembershipDTO, WorkspaceMemberDTO


class MembershipRepository(Protocol):
    async def add(self, workspace_id: UUID, user_id: UUID, role: WorkspaceRole) -> bool: ...

    async def get_by_user(self, user_id: UUID) -> MembershipDTO | None: ...

    async def get_role(self, workspace_id: UUID, user_id: UUID) -> WorkspaceRole | None: ...

    async def list_members(self, workspace_id: UUID, limit: int) -> list[WorkspaceMemberDTO]: ...

    async def count(self, workspace_id: UUID) -> int: ...
