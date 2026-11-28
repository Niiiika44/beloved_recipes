from collections.abc import Collection
from datetime import timedelta
from typing import Protocol
from uuid import UUID

from app.modules.identity.service.dto import ReleasedNicknameDTO


class NicknameRepository(Protocol):
    async def lock(self, nicknames: Collection[str]) -> None: ...

    async def get_owner(self, nickname: str) -> UUID | None: ...

    async def get_release(self, nickname: str) -> ReleasedNicknameDTO | None: ...

    async def change(self, user_id: UUID, current: str | None, new: str) -> None: ...

    async def purge_released(self, older_than: timedelta) -> None: ...
