from dataclasses import replace
from uuid import UUID

from app.core.exceptions import QuotaExceededError, RateLimitedError
from app.modules.catalog.domain.enums import ImageStatus
from app.modules.catalog.domain.exceptions import (
    ImageNotFoundError,
    ImageNotUploadableError,
    ImageNotUploadedError,
)
from app.modules.catalog.domain.images import (
    ESTIMATED_PENDING_BYTES,
    UPLOAD_URL_TTL,
    check_upload_size,
    upload_key,
)
from app.modules.catalog.domain.limits import IMAGE_UPLOAD_LIMIT
from app.modules.catalog.domain.quotas import IMAGE_BYTES_PER_WORKSPACE
from app.modules.catalog.service.dto import ImageDTO, UploadRequestResultDTO
from app.modules.catalog.service.image_views import with_urls
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.image_urls import ImageUrls
from app.modules.catalog.service.ports.object_storage import ObjectStorage
from app.modules.catalog.service.ports.rate_limiter import RateLimiter
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.catalog.service.workspace_lock import lock_workspace
from app.modules.identity.service.dto import WorkspaceAccessDTO

IMAGE_UPLOAD_PREFIX = "image_upload:"


async def request_upload(
    access: WorkspaceAccessDTO,
    declared_bytes: int,
    uow: UnitOfWork,
    limiter: RateLimiter,
    storage: ObjectStorage,
    audit: AuditEvents,
    quota: int = IMAGE_BYTES_PER_WORKSPACE,
) -> UploadRequestResultDTO:
    check_upload_size(declared_bytes)
    retry_after = await limiter.hit(
        IMAGE_UPLOAD_PREFIX + str(access.workspace_id), IMAGE_UPLOAD_LIMIT
    )
    if retry_after is not None:
        raise RateLimitedError("Image upload rate limit exceeded", retry_after)
    async with uow:
        await lock_workspace(access, uow)
        used = await uow.images.used_bytes(access.workspace_id, ESTIMATED_PENDING_BYTES)
        if used + ESTIMATED_PENDING_BYTES > quota:
            raise QuotaExceededError("image_bytes", quota)
        image_id = await uow.images.create(access.workspace_id, access.user_id, declared_bytes)
        await uow.commit()
    ticket = await storage.presign_upload(
        upload_key(access.workspace_id, image_id), declared_bytes, UPLOAD_URL_TTL
    )
    audit.image_upload_requested(access.workspace_id, access.user_id, image_id)
    return UploadRequestResultDTO(image_id=image_id, ticket=ticket)


async def _existing(access: WorkspaceAccessDTO, image_id: UUID, uow: UnitOfWork) -> ImageDTO:
    image = await uow.images.get(access.workspace_id, image_id)
    if image is None:
        raise ImageNotFoundError()
    return image


def _ensure_uploadable(image: ImageDTO) -> None:
    if image.status in (ImageStatus.FAILED, ImageStatus.DELETING):
        raise ImageNotUploadableError()


async def complete_upload(
    access: WorkspaceAccessDTO, image_id: UUID, uow: UnitOfWork, storage: ObjectStorage
) -> ImageDTO:
    async with uow:
        image = await _existing(access, image_id, uow)
    _ensure_uploadable(image)
    if image.status is not ImageStatus.AWAITING_UPLOAD:
        return image
    size = await storage.size_of(upload_key(access.workspace_id, image_id))
    if size != image.declared_bytes:
        raise ImageNotUploadedError()
    async with uow:
        await lock_workspace(access, uow)
        if await uow.images.mark_uploaded(access.workspace_id, image_id):
            await uow.commit()
            return replace(image, status=ImageStatus.PENDING)
        current = await _existing(access, image_id, uow)
    _ensure_uploadable(current)
    return current


async def get_image(
    access: WorkspaceAccessDTO, image_id: UUID, uow: UnitOfWork, urls: ImageUrls
) -> ImageDTO:
    async with uow:
        image = await _existing(access, image_id, uow)
    return with_urls(image, access.workspace_id, urls)
