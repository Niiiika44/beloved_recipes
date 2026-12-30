from collections.abc import Collection
from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, exists, func, insert, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.queues import QueueStateDTO
from app.modules.catalog.domain.enums import ImageStatus
from app.modules.catalog.infrastructure.models import Image, Recipe
from app.modules.catalog.service.dto import DoomedImageDTO, ImageDTO, ImageJobDTO


def image_dto(image: Image) -> ImageDTO:
    return ImageDTO(
        id=image.id,
        status=image.status,
        declared_bytes=image.declared_bytes,
        width=image.width,
        height=image.height,
    )


class SqlImageRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def used_bytes(self, workspace_id: UUID, pending_estimate: int) -> int:
        waiting = Image.status.in_([ImageStatus.AWAITING_UPLOAD, ImageStatus.PENDING])
        stored = Image.status.in_([ImageStatus.READY, ImageStatus.DELETING])
        query = select(
            func.count().filter(waiting) * pending_estimate
            + func.coalesce(func.sum(Image.stored_bytes).filter(stored), 0)
        ).where(Image.workspace_id == workspace_id)
        return await self._session.scalar(query) or 0

    async def create(self, workspace_id: UUID, user_id: UUID, declared_bytes: int) -> UUID:
        query = (
            insert(Image)
            .values(workspace_id=workspace_id, created_by=user_id, declared_bytes=declared_bytes)
            .returning(Image.id)
        )
        result = await self._session.execute(query)
        return result.scalar_one()

    async def get(self, workspace_id: UUID, image_id: UUID) -> ImageDTO | None:
        query = select(Image).where(Image.workspace_id == workspace_id, Image.id == image_id)
        result = await self._session.execute(query.execution_options(populate_existing=True))
        image = result.scalar_one_or_none()
        return None if image is None else image_dto(image)

    async def mark_uploaded(self, workspace_id: UUID, image_id: UUID) -> bool:
        query = (
            update(Image)
            .where(
                Image.workspace_id == workspace_id,
                Image.id == image_id,
                Image.status == ImageStatus.AWAITING_UPLOAD,
            )
            .values(status=ImageStatus.PENDING, available_at=func.now(), updated_at=func.now())
            .returning(Image.id)
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none() is not None

    async def lock_attachable(self, workspace_id: UUID, image_id: UUID) -> bool:
        query = (
            select(Image.id)
            .where(
                Image.workspace_id == workspace_id,
                Image.id == image_id,
                Image.status.in_(
                    [ImageStatus.AWAITING_UPLOAD, ImageStatus.PENDING, ImageStatus.READY]
                ),
            )
            .with_for_update(read=True, key_share=True)
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none() is not None

    async def release(self, image_id: UUID) -> None:
        query = update(Image).where(Image.id == image_id).values(updated_at=func.now())
        await self._session.execute(query)

    async def claim(self, batch: int, lease: timedelta) -> list[ImageJobDTO]:
        query_select = (
            select(Image.id)
            .where(
                text("status = 'pending'"),
                Image.available_at <= func.now(),
                or_(Image.locked_until.is_(None), Image.locked_until < func.now()),
            )
            .order_by(Image.available_at)
            .limit(batch)
            .with_for_update(skip_locked=True)
        )
        query_update = (
            update(Image)
            .where(Image.id.in_(query_select))
            .values(
                attempts=Image.attempts + 1,
                locked_until=func.now() + lease,
                updated_at=func.now(),
            )
            .returning(Image.id, Image.workspace_id, Image.attempts)
        )
        result = await self._session.execute(query_update)
        return [
            ImageJobDTO(id=row.id, workspace_id=row.workspace_id, attempts=row.attempts)
            for row in result
        ]

    async def mark_ready(self, image_id: UUID, size: int, width: int, height: int) -> bool:
        query = (
            update(Image)
            .where(Image.id == image_id, text("status = 'pending'"))
            .values(
                status=ImageStatus.READY,
                stored_bytes=size,
                width=width,
                height=height,
                locked_until=None,
                last_error=None,
                updated_at=func.now(),
            )
            .returning(Image.id)
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none() is not None

    async def retry(self, image_id: UUID, delay: timedelta, error: str) -> None:
        query = (
            update(Image)
            .where(Image.id == image_id, text("status = 'pending'"))
            .values(
                available_at=func.now() + delay,
                locked_until=None,
                last_error=error,
                updated_at=func.now(),
            )
        )
        await self._session.execute(query)

    async def fail(self, image_id: UUID, error: str) -> None:
        query = (
            update(Image)
            .where(Image.id == image_id, text("status = 'pending'"))
            .values(
                status=ImageStatus.FAILED,
                locked_until=None,
                last_error=error,
                updated_at=func.now(),
            )
        )
        await self._session.execute(query)

    async def lock_abandoned(self, age: timedelta, limit: int) -> list[UUID]:
        query = (
            select(Image.id)
            .where(
                Image.status == ImageStatus.AWAITING_UPLOAD,
                Image.created_at < func.now() - age,
            )
            .order_by(Image.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(await self._session.scalars(query))

    async def reject_uploads(self, image_ids: Collection[UUID], error: str) -> None:
        query = (
            update(Image)
            .where(Image.id.in_(image_ids), Image.status == ImageStatus.AWAITING_UPLOAD)
            .values(status=ImageStatus.FAILED, last_error=error, updated_at=func.now())
        )
        await self._session.execute(query)

    async def lock_detached(self, rest: timedelta, limit: int) -> list[UUID]:
        query = (
            select(Image.id)
            .where(
                Image.status.in_([ImageStatus.READY, ImageStatus.FAILED]),
                Image.updated_at < func.now() - rest,
                ~exists().where(Recipe.image_id == Image.id),
            )
            .order_by(Image.updated_at)
            .limit(limit)
            .with_for_update(of=Image, skip_locked=True)
        )
        return list(await self._session.scalars(query))

    async def mark_deleting(self, image_ids: Collection[UUID]) -> None:
        query = (
            update(Image)
            .where(Image.id.in_(image_ids))
            .values(status=ImageStatus.DELETING, updated_at=func.now())
        )
        await self._session.execute(query)

    async def list_deleting(self, after: UUID | None, limit: int) -> list[DoomedImageDTO]:
        query = select(Image.id, Image.workspace_id).where(Image.status == ImageStatus.DELETING)
        if after is not None:
            query = query.where(Image.id > after)
        result = await self._session.execute(query.order_by(Image.id).limit(limit))
        return [DoomedImageDTO(id=row.id, workspace_id=row.workspace_id) for row in result]

    async def delete(self, image_ids: Collection[UUID]) -> None:
        await self._session.execute(delete(Image).where(Image.id.in_(image_ids)))

    async def queue_state(self) -> QueueStateDTO:
        oldest = func.min(Image.available_at).filter(Image.available_at <= func.now())
        query = (
            select(
                func.count().label("pending"),
                func.coalesce(func.extract("epoch", func.now() - oldest), 0).label(
                    "oldest_seconds"
                ),
            )
            .select_from(Image)
            .where(text("status = 'pending'"))
        )
        row = (await self._session.execute(query)).one()
        return QueueStateDTO(pending=row.pending, oldest_seconds=float(row.oldest_seconds))
