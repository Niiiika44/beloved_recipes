from datetime import timedelta
from typing import Protocol
from uuid import UUID

from app.modules.identity.domain.enums import EmailPurpose
from app.modules.identity.service.dto import EmailJobDTO


class EmailJobRepository(Protocol):
    async def enqueue(self, purpose: EmailPurpose, user_id: UUID) -> None: ...

    async def claim(self, batch: int, lease: timedelta) -> list[EmailJobDTO]: ...

    async def complete(self, job_id: UUID) -> None: ...

    async def retry(self, job_id: UUID, delay: timedelta, error: str) -> None: ...

    async def fail(self, job_id: UUID, error: str) -> None: ...

    async def purge_failed(self, older_than: timedelta) -> None: ...
