from datetime import timedelta
from typing import Protocol

from app.modules.identity.service.dto import PendingLoginDTO


class LoginStateStore(Protocol):
    async def save(self, state: str, pending: PendingLoginDTO, ttl: timedelta) -> None: ...

    async def pop(self, state: str) -> PendingLoginDTO | None: ...
