import tempfile
import time
from datetime import timedelta
from pathlib import Path

import structlog

from app.core.exceptions import DependencyUnavailableError
from app.modules.catalog.domain.images import (
    IMAGE_MAX_ATTEMPTS,
    IMAGE_TIMEOUT_ATTEMPTS,
    SOURCE_MAX_BYTES,
    retry_delay,
    upload_key,
    variant_key,
)
from app.modules.catalog.service.dto import ImageJobDTO, ProcessedImageDTO
from app.modules.catalog.service.exceptions import ImageRejectedError
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.image_processor import ImageProcessor
from app.modules.catalog.service.ports.image_telemetry import ImageTelemetry
from app.modules.catalog.service.ports.object_storage import ObjectStorage
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork

logger = structlog.get_logger(__name__)


class ImageProcessingService:
    def __init__(
        self,
        uow: UnitOfWork,
        storage: ObjectStorage,
        processor: ImageProcessor,
        audit: AuditEvents,
        telemetry: ImageTelemetry,
        batch: int,
        lease: timedelta,
    ) -> None:
        self._uow = uow
        self._storage = storage
        self._processor = processor
        self._audit = audit
        self._telemetry = telemetry
        self._batch = batch
        self._lease = lease

    async def process_batch(self) -> int:
        async with self._uow:
            jobs = await self._uow.images.claim(batch=self._batch, lease=self._lease)
            await self._uow.commit()
        for job in jobs:
            started = time.perf_counter()
            with self._telemetry.job(job.id):
                await self._process(job)
            self._telemetry.attempt_took(time.perf_counter() - started)
        return len(jobs)

    async def _process(self, job: ImageJobDTO) -> None:
        if job.attempts > IMAGE_MAX_ATTEMPTS:
            await self._fail(job, "attempts_exhausted")
            return
        try:
            processed = await self._make_variants(job)
            if processed is None:
                await self._fail(job, "not_uploaded")
                return
            for size, content in processed.variants.items():
                await self._storage.upload_variant(
                    variant_key(job.workspace_id, job.id, size), content
                )
        except ImageRejectedError as exc:
            if exc.reason == "timeout" and job.attempts < IMAGE_TIMEOUT_ATTEMPTS:
                await self._retry_or_fail(job, exc.reason)
            else:
                await self._fail(job, exc.reason)
        except DependencyUnavailableError:
            await self._retry_or_fail(job, "storage_unavailable")
        except Exception:
            logger.exception("image.unexpected_error", **_fields(job))
            await self._retry_or_fail(job, "unexpected")
        else:
            await self._complete(job, processed)

    async def _make_variants(self, job: ImageJobDTO) -> ProcessedImageDTO | None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            size = await self._storage.download(
                upload_key(job.workspace_id, job.id), source, SOURCE_MAX_BYTES
            )
            if size is None:
                return None
            return await self._processor.process(source)

    async def _complete(self, job: ImageJobDTO, processed: ProcessedImageDTO) -> None:
        size = sum(len(content) for content in processed.variants.values())
        async with self._uow:
            marked = await self._uow.images.mark_ready(
                job.id, size, processed.width, processed.height
            )
            await self._uow.commit()
        if not marked:
            self._telemetry.attempt_finished("skipped", "no_longer_pending")
            logger.warning("image.no_longer_pending", **_fields(job))
            return
        self._telemetry.attempt_finished("ready")
        self._audit.image_processed(
            job.workspace_id, job.id, processed.width, processed.height, size
        )
        try:
            await self._storage.delete([upload_key(job.workspace_id, job.id)])
        except DependencyUnavailableError:
            logger.warning("image.source_not_deleted", **_fields(job))

    async def _retry_or_fail(self, job: ImageJobDTO, error: str) -> None:
        if job.attempts >= IMAGE_MAX_ATTEMPTS:
            await self._fail(job, error)
            return
        delay = retry_delay(job.attempts)
        async with self._uow:
            await self._uow.images.retry(job.id, delay, error)
            await self._uow.commit()
        self._telemetry.attempt_finished("retry", error)
        logger.warning(
            "image.retry", error=error, delay_seconds=delay.total_seconds(), **_fields(job)
        )

    async def _fail(self, job: ImageJobDTO, error: str) -> None:
        async with self._uow:
            await self._uow.images.fail(job.id, error)
            await self._uow.commit()
        self._telemetry.attempt_finished("failed", error)
        self._audit.image_rejected(job.workspace_id, job.id, error)


def _fields(job: ImageJobDTO) -> dict[str, object]:
    return {
        "image_id": str(job.id),
        "workspace_id": str(job.workspace_id),
        "attempts": job.attempts,
    }
