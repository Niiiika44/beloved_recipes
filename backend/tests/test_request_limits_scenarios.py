import uuid
from collections.abc import Awaitable, Callable

import pytest
from fakes import FakeEvents, FakeLimiter

from app.core.exceptions import DependencyUnavailableError, RateLimitedError
from app.modules.identity.domain.limits import (
    TOKEN_IP_LIMIT,
    USER_READS_LIMIT,
    USER_WRITES_LIMIT,
    WORKSPACE_ACTIONS_LIMIT,
)
from app.modules.identity.service.request_limits import (
    limit_token_attempt,
    limit_user_request,
    limit_workspace_action,
)

USER_ID = uuid.UUID("01900000-0000-7000-8000-0000000000aa")
WORKSPACE_ID = uuid.UUID("01900000-0000-7000-8000-0000000000bb")
ADDRESS = "198.51.100.7"


@pytest.mark.parametrize(
    ("is_read", "key", "rule"),
    [
        (True, f"user_reads:{USER_ID}", USER_READS_LIMIT),
        (False, f"user_writes:{USER_ID}", USER_WRITES_LIMIT),
    ],
    ids=["read", "write"],
)
async def test_user_request_is_counted_by_its_kind(is_read: bool, key: str, rule: object) -> None:
    limiter = FakeLimiter()
    events = FakeEvents()

    await limit_user_request(USER_ID, is_read, limiter, events)

    assert limiter.hits == [(key, rule)]
    assert events.recorded == []


@pytest.mark.parametrize(
    ("is_read", "action"), [(True, "read_request"), (False, "write_request")], ids=["read", "write"]
)
async def test_refused_user_request_reports_the_wait_and_its_kind(
    is_read: bool, action: str
) -> None:
    events = FakeEvents()

    with pytest.raises(RateLimitedError) as caught:
        await limit_user_request(USER_ID, is_read, FakeLimiter(retry_after=17), events)

    assert caught.value.retry_after_seconds == 17
    assert events.recorded == [("rate_limited", action, "user")]


async def test_workspace_action_is_counted_per_workspace() -> None:
    limiter = FakeLimiter()
    events = FakeEvents()

    await limit_workspace_action(WORKSPACE_ID, limiter, events)

    assert limiter.hits == [(f"workspace_actions:{WORKSPACE_ID}", WORKSPACE_ACTIONS_LIMIT)]
    assert events.recorded == []


async def test_refused_workspace_action_reports_the_workspace_scope() -> None:
    events = FakeEvents()

    with pytest.raises(RateLimitedError) as caught:
        await limit_workspace_action(WORKSPACE_ID, FakeLimiter(retry_after=9), events)

    assert caught.value.retry_after_seconds == 9
    assert events.recorded == [("rate_limited", "workspace_action", "workspace")]


@pytest.mark.parametrize(
    ("client_ip", "key"),
    [(ADDRESS, f"token_ip:{ADDRESS}"), (None, "token_ip:unknown")],
    ids=["known", "unknown"],
)
async def test_token_attempt_is_counted_per_address(client_ip: str | None, key: str) -> None:
    limiter = FakeLimiter()
    events = FakeEvents()

    await limit_token_attempt(client_ip, limiter, events)

    assert limiter.hits == [(key, TOKEN_IP_LIMIT)]
    assert events.recorded == []


async def test_refused_token_attempt_reports_the_address_scope() -> None:
    events = FakeEvents()

    with pytest.raises(RateLimitedError) as caught:
        await limit_token_attempt(ADDRESS, FakeLimiter(retry_after=31), events)

    assert caught.value.retry_after_seconds == 31
    assert events.recorded == [("rate_limited", "token_attempt", "ip")]


@pytest.mark.parametrize(
    "attempt",
    [
        lambda limiter, events: limit_user_request(USER_ID, True, limiter, events),
        lambda limiter, events: limit_workspace_action(WORKSPACE_ID, limiter, events),
        lambda limiter, events: limit_token_attempt(ADDRESS, limiter, events),
    ],
    ids=["user", "workspace", "token"],
)
async def test_limiter_failure_is_passed_on_without_an_event(
    attempt: Callable[[FakeLimiter, FakeEvents], Awaitable[None]],
) -> None:
    events = FakeEvents()

    with pytest.raises(DependencyUnavailableError):
        await attempt(FakeLimiter(failure=DependencyUnavailableError("down")), events)

    assert events.recorded == []
