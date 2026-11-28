from typing import Protocol
from uuid import UUID

from app.modules.identity.service.dto import SessionDTO


class SessionStore(Protocol):
    async def create(self, user_id: UUID, credentials_version: int) -> str: ...

    async def resolve(self, token: str) -> SessionDTO | None: ...

    async def revoke(self, token: str) -> None: ...
