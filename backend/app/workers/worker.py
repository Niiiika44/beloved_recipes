import asyncio
import signal
import time
from datetime import timedelta

import structlog

from app.core import idempotency_store
from app.core.config import Settings, get_settings
from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.idempotency import IDEMPOTENCY_PURGE_BATCH
from app.core.logging import configure_logging
from app.core.metrics import WORKER_HEARTBEAT, start_metrics_server
from app.core.queues import QueueStateDTO
from app.core.redis import close_redis, get_redis
from app.core.tracing import start_tracing
from app.modules.identity.infrastructure.instrumented_delivery_telemetry import (
    InstrumentedDeliveryTelemetry,
)
from app.modules.identity.infrastructure.redis_one_time_token_store import RedisOneTimeTokenStore
from app.modules.identity.infrastructure.smtp_mailer import SMTP_TIMEOUT_SECONDS, SmtpMailer
from app.modules.identity.infrastructure.uow import SqlAlchemyUnitOfWork
from app.modules.identity.service.mail_delivery import MailDeliveryService
from app.modules.identity.service.maintenance import purge_expired
from app.workers.common import measure_queue_until, wait

logger = structlog.get_logger(__name__)

CLEANUP_INTERVAL_SECONDS = 3600.0
QUEUE = "mail"


def _check_lease(batch_size: int, lease_seconds: float) -> None:
    if lease_seconds <= batch_size * SMTP_TIMEOUT_SECONDS:
        raise ValueError(
            f"MAIL_WORKER__LEASE_SECONDS={lease_seconds} must exceed "
            f"batch_size × SMTP timeout = {batch_size * SMTP_TIMEOUT_SECONDS:.0f}"
        )


def _build_service(settings: Settings) -> MailDeliveryService:
    return MailDeliveryService(
        uow=SqlAlchemyUnitOfWork(get_session_factory()),
        tokens=RedisOneTimeTokenStore(
            client=get_redis(),
            operation_timeout_seconds=settings.token.operation_timeout_seconds,
        ),
        mailer=SmtpMailer(settings.mail),
        telemetry=InstrumentedDeliveryTelemetry(),
        public_base_url=settings.app.public_base_url,
        batch=settings.mail_worker.batch_size,
        lease=timedelta(seconds=settings.mail_worker.lease_seconds),
    )


async def _purge_idempotency_keys() -> int:
    removed = 0
    while True:
        async with get_session_factory()() as session:
            batch = await idempotency_store.purge_expired(session)
            await session.commit()
        removed += batch
        if batch < IDEMPOTENCY_PURGE_BATCH:
            return removed


async def _cleanup() -> None:
    try:
        await purge_expired(SqlAlchemyUnitOfWork(get_session_factory()))
        removed = await _purge_idempotency_keys()
    except Exception:
        logger.exception("worker.cleanup_failed")
    else:
        logger.info("worker.cleanup_done", idempotency_keys_removed=removed)


async def _measure_queue() -> QueueStateDTO:
    async with SqlAlchemyUnitOfWork(get_session_factory()) as uow:
        return await uow.email_jobs.queue_state()


async def _deliver_until(
    stop: asyncio.Event, service: MailDeliveryService, poll_interval_seconds: float
) -> None:
    last_cleanup: float | None = None
    while not stop.is_set():
        WORKER_HEARTBEAT.labels(QUEUE).set_to_current_time()
        now = time.monotonic()
        if last_cleanup is None or now - last_cleanup >= CLEANUP_INTERVAL_SECONDS:
            await _cleanup()
            last_cleanup = now
        try:
            taken = await service.deliver_batch()
        except Exception:
            logger.exception("worker.batch_failed")
            taken = 0
        if taken == 0:
            await wait(stop, poll_interval_seconds)


async def run() -> None:
    configure_logging()
    settings = get_settings()
    _check_lease(settings.mail_worker.batch_size, settings.mail_worker.lease_seconds)
    service = _build_service(settings)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    stop_metrics = start_metrics_server(settings, settings.metrics.worker_port, get_engine())
    stop_tracing = start_tracing(settings.tracing, "beloved-recipes-worker", get_engine())
    logger.info("worker.started")
    try:
        async with asyncio.TaskGroup() as work:
            work.create_task(
                _deliver_until(stop, service, settings.mail_worker.poll_interval_seconds)
            )
            work.create_task(measure_queue_until(stop, QUEUE, _measure_queue))
    finally:
        stop_metrics()
        await dispose_engine()
        await close_redis()
        stop_tracing()
        logger.info("worker.stopped")


if __name__ == "__main__":
    asyncio.run(run())
