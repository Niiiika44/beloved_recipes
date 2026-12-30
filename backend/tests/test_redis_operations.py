import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta

import pytest
from metrics_probe import free_port, sample
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError

from app.core.config import get_settings
from app.core.exceptions import DependencyUnavailableError
from app.core.limits import RateLimit
from app.core.rate_limit import RedisRateLimiter
from app.core.redis import close_redis, get_redis, redis_operation
from app.modules.identity.domain.enums import TokenPurpose
from app.modules.identity.infrastructure.redis_login_state_store import RedisLoginStateStore
from app.modules.identity.infrastructure.redis_one_time_token_store import RedisOneTimeTokenStore
from app.modules.identity.infrastructure.redis_session_store import RedisSessionStore

STORES = ("session", "rate_limit", "token", "login_state")
REASONS = ("timeout", "connection")
TOKEN = "t" * 43
TIMEOUT = 0.2

type Operation = Callable[[Redis], Awaitable[object]]


def _session(client: Redis) -> Awaitable[object]:
    store = RedisSessionStore(client, 60, 600, TIMEOUT, now=lambda: datetime.now(UTC))
    return store.resolve(TOKEN)


def _rate_limit(client: Redis) -> Awaitable[object]:
    rule = RateLimit(name="probe", limit=3, window=timedelta(minutes=1))
    return RedisRateLimiter(client, TIMEOUT).hit("probe", rule)


def _token(client: Redis) -> Awaitable[object]:
    return RedisOneTimeTokenStore(client, TIMEOUT).peek(TokenPurpose.EMAIL_CONFIRM, TOKEN)


def _login_state(client: Redis) -> Awaitable[object]:
    return RedisLoginStateStore(client, TIMEOUT).pop(TOKEN)


OPERATIONS = [
    pytest.param("session", _session, id="session"),
    pytest.param("rate_limit", _rate_limit, id="rate_limit"),
    pytest.param("token", _token, id="token"),
    pytest.param("login_state", _login_state, id="login_state"),
]


def _operations() -> dict[str, float]:
    return {store: sample("redis_operation_seconds_count", store=store) for store in STORES}


def _failures() -> dict[tuple[str, str], float]:
    return {
        (store, reason): sample("redis_failures_total", store=store, reason=reason)
        for store in STORES
        for reason in REASONS
    }


@pytest.fixture
def fresh_client() -> Iterator[None]:
    get_settings.cache_clear()
    get_redis.cache_clear()

    yield

    get_settings.cache_clear()
    get_redis.cache_clear()


@pytest.fixture
async def hanging_port() -> AsyncIterator[int]:
    writers: list[asyncio.StreamWriter] = []

    async def swallow(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        await reader.read()

    server = await asyncio.start_server(swallow, "127.0.0.1", 0)

    yield server.sockets[0].getsockname()[1]

    for writer in writers:
        writer.close()
    server.close()
    await server.wait_closed()


@pytest.mark.usefixtures("_point_redis_at_container", "fresh_client")
@pytest.mark.parametrize(("store", "operation"), OPERATIONS)
async def test_operation_is_measured_under_its_own_store(store: str, operation: Operation) -> None:
    operations, failures = _operations(), _failures()

    await operation(get_redis())
    await close_redis()

    assert _operations() == operations | {store: operations[store] + 1}
    assert _failures() == failures


@pytest.mark.usefixtures("fresh_client")
@pytest.mark.parametrize(("store", "operation"), OPERATIONS)
async def test_stopped_redis_fails_at_once_as_a_connection_failure(
    monkeypatch: pytest.MonkeyPatch, store: str, operation: Operation
) -> None:
    monkeypatch.setenv("REDIS__PORT", str(free_port()))
    operations, failures = _operations(), _failures()
    client = get_redis()

    started = time.monotonic()
    with pytest.raises(DependencyUnavailableError):
        await operation(client)
    elapsed = time.monotonic() - started
    await close_redis()

    key = (store, "connection")
    assert elapsed < 0.1
    assert _failures() == failures | {key: failures[key] + 1}
    assert _operations()[store] - operations[store] == 1


@pytest.mark.usefixtures("fresh_client")
@pytest.mark.parametrize(("store", "operation"), OPERATIONS)
async def test_hanging_redis_is_a_timeout_failure(
    monkeypatch: pytest.MonkeyPatch, hanging_port: int, store: str, operation: Operation
) -> None:
    monkeypatch.setenv("REDIS__PORT", str(hanging_port))
    failures, seconds = _failures(), sample("redis_operation_seconds_sum", store=store)

    with pytest.raises(DependencyUnavailableError):
        await operation(get_redis())
    await close_redis()

    key = (store, "timeout")
    assert _failures() == failures | {key: failures[key] + 1}
    spent = sample("redis_operation_seconds_sum", store=store) - seconds
    assert TIMEOUT * 0.9 <= spent < 1


async def _operate(error: Exception) -> None:
    async with redis_operation("session", 1.0, DependencyUnavailableError, "unavailable"):
        raise error


async def test_exhausted_pool_is_a_connection_failure() -> None:
    before = _failures()[("session", "connection")]

    with pytest.raises(DependencyUnavailableError, match="unavailable") as caught:
        await _operate(RedisConnectionError("No connection available."))

    assert isinstance(caught.value.__cause__, RedisConnectionError)
    assert _failures()[("session", "connection")] - before == 1


async def test_error_in_our_command_is_not_an_outage() -> None:
    before = _failures()

    with pytest.raises(ResponseError):
        await _operate(ResponseError("wrong number of arguments"))

    assert _failures() == before
