import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress

import structlog

from app.core.metrics import QUEUE_OLDEST, QUEUE_PENDING
from app.core.queues import QueueStateDTO

logger = structlog.get_logger(__name__)

QUEUE_MEASURE_INTERVAL_SECONDS = 15.0


async def wait(stop: asyncio.Event, seconds: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


async def measure_queue_until(
    stop: asyncio.Event, queue: str, measure: Callable[[], Awaitable[QueueStateDTO]]
) -> None:
    while not stop.is_set():
        try:
            state = await measure()
        except Exception:
            logger.exception("worker.queue_not_measured", queue=queue)
        else:
            QUEUE_PENDING.labels(queue).set(state.pending)
            QUEUE_OLDEST.labels(queue).set(state.oldest_seconds)
        await wait(stop, QUEUE_MEASURE_INTERVAL_SECONDS)
