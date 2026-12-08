from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from app.modules.identity.service.dto import InviteDTO, InvitePreviewDTO, InviteRecordDTO


class InviteRepository(Protocol):
    async def create(
        self, workspace_id: UUID, created_by: UUID, token_hash: bytes, ttl: timedelta
    ) -> InviteDTO: ...

    async def count_active(self, workspace_id: UUID, now: datetime) -> int: ...

    async def list_active(
        self, workspace_id: UUID, now: datetime, limit: int
    ) -> list[InviteDTO]: ...

    async def get_record_for_update(
        self, workspace_id: UUID, invite_id: UUID
    ) -> InviteRecordDTO | None: ...

    async def mark_revoked(self, invite_id: UUID) -> None: ...

    async def find_by_token_hash(self, token_hash: bytes) -> InviteRecordDTO | None: ...

    async def get_preview(self, invite_id: UUID) -> InvitePreviewDTO | None: ...

    async def mark_used(self, invite_id: UUID, user_id: UUID) -> None: ...

    async def purge(self, older_than: timedelta) -> None: ...

    async def revoke_created_by(
        self, workspace_id: UUID, user_id: UUID, now: datetime
    ) -> list[UUID]: ...
