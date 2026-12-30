from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.queues import QueueStateDTO
from app.modules.identity.domain.enums import EmailJobStatus, EmailPurpose
from app.modules.identity.infrastructure.models import EmailJob
from app.modules.identity.service.dto import EmailJobDTO


class SqlEmailJobRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def enqueue(self, purpose: EmailPurpose, user_id: UUID) -> None:
        query = (
            insert(EmailJob)
            .values(user_id=user_id, purpose=purpose)
            .on_conflict_do_nothing(
                index_elements=[EmailJob.user_id, EmailJob.purpose],
                index_where=text("status = 'pending'"),
            )
        )
        await self._session.execute(query)

    async def claim(self, batch: int, lease: timedelta) -> list[EmailJobDTO]:
        query_select = (
            select(EmailJob.id)
            .where(
                text("status = 'pending'"),
                EmailJob.available_at <= func.now(),
                or_(EmailJob.locked_until.is_(None), EmailJob.locked_until < func.now()),
            )
            .limit(batch)
            .with_for_update(skip_locked=True)
            .order_by(EmailJob.available_at)
        )
        query_update = (
            update(EmailJob)
            .where(EmailJob.id.in_(query_select))
            .values(
                attempts=EmailJob.attempts + 1,
                locked_until=func.now() + lease,
                updated_at=func.now(),
            )
            .returning(EmailJob.id, EmailJob.user_id, EmailJob.purpose, EmailJob.attempts)
        )
        result = await self._session.execute(query_update)
        email_jobs = result.all()
        return [
            EmailJobDTO(
                id=email.id, user_id=email.user_id, purpose=email.purpose, attempts=email.attempts
            )
            for email in email_jobs
        ]

    async def complete(self, job_id: UUID) -> None:
        query = delete(EmailJob).where(EmailJob.id == job_id)
        await self._session.execute(query)

    async def retry(self, job_id: UUID, delay: timedelta, error: str) -> None:
        query = (
            update(EmailJob)
            .where(EmailJob.id == job_id)
            .values(
                locked_until=None,
                last_error=error,
                available_at=func.now() + delay,
                updated_at=func.now(),
            )
        )
        await self._session.execute(query)

    async def fail(self, job_id: UUID, error: str) -> None:
        query = (
            update(EmailJob)
            .where(EmailJob.id == job_id)
            .values(
                locked_until=None,
                last_error=error,
                status=EmailJobStatus.FAILED,
                updated_at=func.now(),
            )
        )
        await self._session.execute(query)

    async def purge_failed(self, older_than: timedelta) -> None:
        query = delete(EmailJob).where(
            EmailJob.status == EmailJobStatus.FAILED,
            EmailJob.updated_at < func.now() - older_than,
        )
        await self._session.execute(query)

    async def queue_state(self) -> QueueStateDTO:
        oldest = func.min(EmailJob.available_at).filter(EmailJob.available_at <= func.now())
        query = (
            select(
                func.count().label("pending"),
                func.coalesce(func.extract("epoch", func.now() - oldest), 0).label(
                    "oldest_seconds"
                ),
            )
            .select_from(EmailJob)
            .where(text("status = 'pending'"))
        )
        row = (await self._session.execute(query)).one()
        return QueueStateDTO(pending=row.pending, oldest_seconds=float(row.oldest_seconds))
