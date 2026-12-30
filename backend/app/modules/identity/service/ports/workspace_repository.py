from collections.abc import Collection
from typing import Protocol
from uuid import UUID

from app.modules.identity.domain.enums import WorkspaceTheme
from app.modules.identity.service.dto import WorkspaceDTO


class WorkspaceRepository(Protocol):
    async def create(self, name: str, theme: WorkspaceTheme) -> WorkspaceDTO: ...

    async def lock(self, workspace_id: UUID) -> bool: ...

    async def get(self, workspace_id: UUID) -> WorkspaceDTO | None: ...

    async def update(
        self, workspace_id: UUID, name: str | None, theme: WorkspaceTheme | None
    ) -> WorkspaceDTO | None: ...

    async def delete(self, workspace_id: UUID) -> None: ...

    async def find(self, workspace_ids: Collection[UUID]) -> set[UUID]: ...
