from typing import Protocol
from uuid import UUID

from app.modules.identity.domain.enums import WorkspaceTheme
from app.modules.identity.service.dto import WorkspaceDTO


class WorkspaceRepository(Protocol):
    async def create(self, name: str, theme: WorkspaceTheme) -> WorkspaceDTO: ...

    async def get(self, workspace_id: UUID) -> WorkspaceDTO | None: ...
