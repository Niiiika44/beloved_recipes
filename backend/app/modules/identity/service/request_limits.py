from uuid import UUID

from app.core.exceptions import RateLimitedError
from app.modules.identity.domain.limits import (
    TOKEN_IP_LIMIT,
    USER_READS_LIMIT,
    USER_WRITES_LIMIT,
    WORKSPACE_ACTIONS_LIMIT,
)
from app.modules.identity.service.ports.rate_limiter import RateLimiter
from app.modules.identity.service.ports.security_events import SecurityEvents

USER_READS_PREFIX = "user_reads:"
USER_WRITES_PREFIX = "user_writes:"
WORKSPACE_ACTIONS_PREFIX = "workspace_actions:"
TOKEN_IP_PREFIX = "token_ip:"  # noqa: S105
UNKNOWN_IP = "unknown"


async def limit_user_request(
    user_id: UUID, is_read: bool, limiter: RateLimiter, events: SecurityEvents
) -> None:
    if is_read:
        user_key = USER_READS_PREFIX + str(user_id)
        retry_after = await limiter.hit(user_key, USER_READS_LIMIT)
    else:
        user_key = USER_WRITES_PREFIX + str(user_id)
        retry_after = await limiter.hit(user_key, USER_WRITES_LIMIT)
    if retry_after is not None:
        events.rate_limited(("read" if is_read else "write") + "_request", "user")
        raise RateLimitedError("User request rate limit exceeded", retry_after)


async def limit_workspace_action(
    workspace_id: UUID, limiter: RateLimiter, events: SecurityEvents
) -> None:
    workspace_key = WORKSPACE_ACTIONS_PREFIX + str(workspace_id)
    retry_after = await limiter.hit(workspace_key, WORKSPACE_ACTIONS_LIMIT)
    if retry_after is not None:
        events.rate_limited("workspace_action", "workspace")
        raise RateLimitedError("Workspace action rate limit exceeded", retry_after)


async def limit_token_attempt(
    client_ip: str | None, limiter: RateLimiter, events: SecurityEvents
) -> None:
    ip_key = TOKEN_IP_PREFIX + (client_ip or UNKNOWN_IP)
    retry_after = await limiter.hit(ip_key, TOKEN_IP_LIMIT)
    if retry_after is not None:
        events.rate_limited("token_attempt", "ip")
        raise RateLimitedError("Token attempt rate limit exceeded", retry_after)
