from typing import Protocol

from app.modules.identity.domain.enums import WorkspaceTheme
from app.modules.identity.service.dto import WorkspaceDTO


class WorkspaceRepository(Protocol):
    async def create(self, name: str, theme: WorkspaceTheme) -> WorkspaceDTO: ...
