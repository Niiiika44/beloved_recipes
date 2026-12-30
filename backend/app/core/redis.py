import asyncio
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Literal

from redis.asyncio import BlockingConnectionPool, Redis
from redis.asyncio import ConnectionError as RedisConnectionError
from redis.asyncio import TimeoutError as RedisTimeoutError

from app.core.config import get_settings
from app.core.exceptions import DependencyUnavailableError
from app.core.metrics import REDIS_FAILURES, REDIS_OPERATION

RedisStore = Literal["session", "rate_limit", "token", "login_state"]


@lru_cache(maxsize=1)
def get_redis() -> Redis:
    settings = get_settings()
    pool = BlockingConnectionPool.from_url(
        settings.redis.dsn,
        max_connections=settings.redis.max_connections,
        timeout=settings.redis.pool_timeout_seconds,
        decode_responses=True,
        socket_timeout=settings.redis.socket_timeout_seconds,
        socket_connect_timeout=settings.redis.socket_connect_timeout_seconds,
        health_check_interval=settings.redis.health_check_interval,
    )
    return Redis.from_pool(pool)


async def close_redis() -> None:
    r = get_redis()
    await r.aclose()
    get_redis.cache_clear()


@asynccontextmanager
async def redis_operation(
    store: RedisStore,
    timeout_seconds: float,
    unavailable: type[DependencyUnavailableError],
    message: str,
) -> AsyncGenerator[None]:
    start = time.perf_counter()
    try:
        async with asyncio.timeout(timeout_seconds):
            yield
    except (TimeoutError, RedisTimeoutError) as exc:
        REDIS_FAILURES.labels(store, "timeout").inc()
        raise unavailable(message) from exc
    except RedisConnectionError as exc:
        REDIS_FAILURES.labels(store, "connection").inc()
        raise unavailable(message) from exc
    finally:
        REDIS_OPERATION.labels(store).observe(time.perf_counter() - start)
