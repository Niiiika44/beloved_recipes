from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.domain.enums import WorkspaceTheme
from app.modules.identity.infrastructure.models import Workspace
from app.modules.identity.service.dto import WorkspaceDTO


class SqlWorkspaceRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    def _to_dto(self, workspace: Workspace) -> WorkspaceDTO:
        return WorkspaceDTO(
            id=workspace.id,
            name=workspace.name,
            theme=WorkspaceTheme(workspace.theme),
            created_at=workspace.created_at,
        )

    async def create(self, name: str, theme: WorkspaceTheme) -> WorkspaceDTO:
        query = insert(Workspace).values(name=name, theme=theme.value).returning(Workspace)
        result = await self._session.execute(query)
        return self._to_dto(result.scalar_one())
