from datetime import timedelta
from typing import Protocol
from uuid import UUID

from app.modules.identity.domain.enums import TokenPurpose
from app.modules.identity.service.dto import OneTimeTokenDTO


class OneTimeTokenStore(Protocol):
    async def issue(
        self, purpose: TokenPurpose, user_id: UUID, credentials_version: int, ttl: timedelta
    ) -> str: ...

    async def consume(self, purpose: TokenPurpose, token: str) -> OneTimeTokenDTO | None: ...

    async def peek(self, purpose: TokenPurpose, token: str) -> OneTimeTokenDTO | None: ...
