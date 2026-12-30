import asyncio
import signal
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import TYPE_CHECKING

import structlog

from app.core.config import ImageWorkerSection, Settings, StorageSection, get_settings
from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.hardening import forbid_process_inspection
from app.core.logging import configure_logging
from app.core.metrics import WORKER_HEARTBEAT, start_metrics_server
from app.core.queues import QueueStateDTO
from app.core.storage import open_storage_client
from app.core.tracing import start_tracing
from app.modules.catalog.infrastructure.identity_workspace_deletions import (
    IdentityWorkspaceDeletions,
)
from app.modules.catalog.infrastructure.image_processing import (
    PROCESS_TIMEOUT_SECONDS,
    VipsImageProcessor,
)
from app.modules.catalog.infrastructure.instrumented_image_telemetry import (
    InstrumentedImageTelemetry,
)
from app.modules.catalog.infrastructure.s3_object_storage import (
    DOWNLOAD_TIMEOUT_SECONDS,
    S3ObjectStorage,
)
from app.modules.catalog.infrastructure.structlog_audit_events import StructlogAuditEvents
from app.modules.catalog.infrastructure.uow import SqlAlchemyCatalogUnitOfWork
from app.modules.catalog.service.image_cleanup import (
    delete_abandoned_uploads,
    delete_detached_images,
    delete_files_of_deleted_workspaces,
    reconcile_storage,
)
from app.modules.catalog.service.image_processing import ImageProcessingService
from app.modules.identity.infrastructure.uow import SqlAlchemyUnitOfWork
from app.workers.common import measure_queue_until, wait

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

logger = structlog.get_logger(__name__)

SHORT_STORAGE_CALLS = 3
STORAGE_ATTEMPTS = 2
QUEUE = "images"
WORKSPACE_FILES_INTERVAL = timedelta(minutes=1)
CLEANUP_INTERVAL = timedelta(hours=1)
RECONCILE_INTERVAL = timedelta(days=1)


def _check_lease(worker: ImageWorkerSection, storage: StorageSection) -> None:
    storage_call = STORAGE_ATTEMPTS * (
        storage.connect_timeout_seconds + storage.read_timeout_seconds
    )
    slowest = worker.batch_size * (
        DOWNLOAD_TIMEOUT_SECONDS + PROCESS_TIMEOUT_SECONDS + SHORT_STORAGE_CALLS * storage_call
    )
    if worker.lease_seconds <= slowest:
        raise ValueError(
            f"IMAGE_WORKER__LEASE_SECONDS={worker.lease_seconds} must exceed "
            f"batch_size × slowest image = {slowest:.0f}"
        )


def _build_storage(settings: Settings, client: S3Client) -> S3ObjectStorage:
    return S3ObjectStorage(client=client, signing_client=client, bucket=settings.storage.bucket)


def _build_service(settings: Settings, storage: S3ObjectStorage) -> ImageProcessingService:
    return ImageProcessingService(
        uow=SqlAlchemyCatalogUnitOfWork(get_session_factory()),
        storage=storage,
        processor=VipsImageProcessor(),
        audit=StructlogAuditEvents(),
        telemetry=InstrumentedImageTelemetry(),
        batch=settings.image_worker.batch_size,
        lease=timedelta(seconds=settings.image_worker.lease_seconds),
    )


async def _measure_queue() -> QueueStateDTO:
    async with SqlAlchemyCatalogUnitOfWork(get_session_factory()) as uow:
        return await uow.images.queue_state()


async def _process_until(
    stop: asyncio.Event, service: ImageProcessingService, poll_interval_seconds: float
) -> None:
    while not stop.is_set():
        WORKER_HEARTBEAT.labels(QUEUE).set_to_current_time()
        try:
            taken = await service.process_batch()
        except Exception:
            logger.exception("images.batch_failed")
            taken = 0
        if taken == 0:
            await wait(stop, poll_interval_seconds)


async def _clean_until(
    stop: asyncio.Event, name: str, interval: timedelta, clean: Callable[[], Awaitable[None]]
) -> None:
    while not stop.is_set():
        try:
            await clean()
        except Exception:
            logger.exception("images.cleanup_failed", cleanup=name)
        await wait(stop, interval.total_seconds())


async def _clean_storage_until(stop: asyncio.Event, storage: S3ObjectStorage) -> None:
    sessions = get_session_factory()

    async def abandoned() -> None:
        await delete_abandoned_uploads(SqlAlchemyCatalogUnitOfWork(sessions))

    async def detached() -> None:
        await delete_detached_images(SqlAlchemyCatalogUnitOfWork(sessions), storage)

    async def workspaces() -> None:
        deletions = IdentityWorkspaceDeletions(SqlAlchemyUnitOfWork(sessions))
        await delete_files_of_deleted_workspaces(deletions, storage)

    async def reconciliation() -> None:
        deletions = IdentityWorkspaceDeletions(SqlAlchemyUnitOfWork(sessions))
        await reconcile_storage(deletions, storage)

    async with asyncio.TaskGroup() as cleanups:
        cleanups.create_task(_clean_until(stop, "abandoned", CLEANUP_INTERVAL, abandoned))
        cleanups.create_task(_clean_until(stop, "detached", CLEANUP_INTERVAL, detached))
        cleanups.create_task(_clean_until(stop, "workspaces", WORKSPACE_FILES_INTERVAL, workspaces))
        cleanups.create_task(
            _clean_until(stop, "reconciliation", RECONCILE_INTERVAL, reconciliation)
        )


async def run() -> None:
    forbid_process_inspection()
    configure_logging()
    settings = get_settings()
    _check_lease(settings.image_worker, settings.storage)
    access_key, secret_key = settings.storage.require_worker_credentials()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    stop_metrics = start_metrics_server(settings, settings.metrics.images_port, get_engine())
    stop_tracing = start_tracing(settings.tracing, "beloved-recipes-images", get_engine())
    try:
        async with open_storage_client(
            settings.storage, settings.storage.endpoint_url, access_key, secret_key
        ) as client:
            logger.info("images.started")
            storage = _build_storage(settings, client)
            async with asyncio.TaskGroup() as work:
                work.create_task(
                    _process_until(
                        stop,
                        _build_service(settings, storage),
                        settings.image_worker.poll_interval_seconds,
                    )
                )
                work.create_task(_clean_storage_until(stop, storage))
                work.create_task(measure_queue_until(stop, QUEUE, _measure_queue))
    finally:
        stop_metrics()
        await dispose_engine()
        stop_tracing()
        logger.info("images.stopped")


if __name__ == "__main__":
    asyncio.run(run())
