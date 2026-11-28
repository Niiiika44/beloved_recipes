from typing import Protocol
from uuid import UUID


class PasswordRepository(Protocol):
    async def set_hash(self, user_id: UUID, password_hash: str) -> None: ...

    async def get_hash(self, user_id: UUID) -> str | None: ...

    async def delete(self, user_id: UUID) -> None: ...
