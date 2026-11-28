from typing import Protocol

from app.modules.identity.service.dto import PasswordCheckDTO


class PasswordHasher(Protocol):
    async def hash_password(self, password: str) -> str: ...

    async def verify(self, password_hash: str, password: str) -> PasswordCheckDTO: ...

    async def verify_dummy(self, password: str) -> None: ...
