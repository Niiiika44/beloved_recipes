from contextlib import AbstractAsyncContextManager

from redis.asyncio import Redis

from app.core.exceptions import DependencyUnavailableError
from app.core.limits import RateLimit
from app.core.metrics import LIMIT_REJECTIONS
from app.core.redis import redis_operation

KEY_PREFIX = "rate_limit:"


class RateLimiterUnavailableError(DependencyUnavailableError):
    pass


class RedisRateLimiter:
    def __init__(
        self,
        client: Redis,
        operation_timeout_seconds: float,
    ):
        self._client = client
        self._operation_timeout_seconds = operation_timeout_seconds

    def _guard(self) -> AbstractAsyncContextManager[None]:
        return redis_operation(
            "rate_limit",
            self._operation_timeout_seconds,
            RateLimiterUnavailableError,
            "Rate limiter is unavailable",
        )

    async def hit(self, key: str, rule: RateLimit) -> int | None:
        full_key = KEY_PREFIX + key
        async with self._guard(), self._client.pipeline(transaction=True) as pipe:
            pipe.incr(full_key)
            pipe.expire(full_key, rule.window, nx=True)
            pipe.ttl(full_key)
            results = await pipe.execute()
        count, _, ttl = results
        if int(count) <= rule.limit:
            return None
        LIMIT_REJECTIONS.labels("rate", rule.name).inc()
        return max(1, int(ttl))
