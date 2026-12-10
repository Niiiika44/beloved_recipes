from typing import Protocol

from app.core.limits import RateLimit


class RateLimiter(Protocol):
    async def hit(self, key: str, rule: RateLimit) -> int | None: ...
