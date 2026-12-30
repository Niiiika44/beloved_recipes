import uuid
from collections.abc import AsyncIterator, MutableMapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import structlog
from fastapi import FastAPI
from redis.asyncio import Redis

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.limits import RateLimit
from app.core.rate_limit import RedisRateLimiter
from app.core.redis import get_redis
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.infrastructure.models import Membership, User, Workspace
from app.modules.identity.infrastructure.redis_session_store import RedisSessionStore
from app.modules.identity.routes.dependencies import get_rate_limiter

API = "/api/v1"
ME = f"{API}/users/me"
WORKSPACES = f"{API}/workspaces"
CONFIRM = f"{API}/auth/email/confirm"
RESET = f"{API}/auth/password/reset"
PROBLEM_JSON = "application/problem+json"
JUNK_TOKEN = "x" * 43


class TwoPerWindow:
    def __init__(self) -> None:
        self._inner = RedisRateLimiter(client=get_redis(), operation_timeout_seconds=1.0)
        self.keys: list[str] = []

    async def hit(self, key: str, rule: RateLimit) -> int | None:
        self.keys.append(key)
        return await self._inner.hit(key, replace(rule, limit=min(rule.limit, 2)))


@pytest.fixture
def limiter(app: FastAPI) -> TwoPerWindow:
    two = TwoPerWindow()
    app.dependency_overrides[get_rate_limiter] = lambda: two
    return two


@pytest.fixture
async def other_address(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app, client=("198.51.100.7", 4321))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as instance:
        yield instance


async def _user(nickname: str | None = "anna") -> User:
    suffix = uuid.uuid4().hex[:8]
    async with get_session_factory()() as session:
        user = User(
            email=f"cook-{suffix}@example.com",
            display_name=f"Cook {suffix}",
            nickname=nickname and f"{nickname}_{suffix}",
        )
        session.add(user)
        await session.commit()
        return user


async def _workspace(owner: User, *members: User) -> uuid.UUID:
    async with get_session_factory()() as session:
        workspace = Workspace(name="Дом")
        session.add(workspace)
        await session.flush()
        session.add(
            Membership(user_id=owner.id, workspace_id=workspace.id, role=WorkspaceRole.OWNER)
        )
        for member in members:
            session.add(
                Membership(user_id=member.id, workspace_id=workspace.id, role=WorkspaceRole.MEMBER)
            )
        await session.commit()
        return workspace.id


async def _signed_in(user: User) -> dict[str, str]:
    settings = get_settings().session
    store = RedisSessionStore(
        client=get_redis(),
        idle_ttl_seconds=settings.idle_ttl_seconds,
        absolute_ttl_seconds=settings.absolute_ttl_seconds,
        operation_timeout_seconds=settings.operation_timeout_seconds,
        now=lambda: datetime.now(UTC),
    )
    token = await store.create(user.id, user.credentials_version)
    return {"Cookie": f"{settings.cookie_name}={token}"}


def _refusals(records: list[MutableMapping[str, Any]]) -> list[tuple[str, str]]:
    return [
        (record["action"], record["scope"])
        for record in records
        if record["event"] == "security.rate_limited"
    ]


def _refused_access(records: list[MutableMapping[str, Any]]) -> list[MutableMapping[str, Any]]:
    return [
        record
        for record in records
        if record["event"] == "http.requested" and record["status"] == 429
    ]


async def test_third_read_within_the_window_is_refused_with_retry_after(
    client: httpx.AsyncClient, limiter: TwoPerWindow
) -> None:
    headers = await _signed_in(await _user())

    responses = [await client.get(ME, headers=headers) for _ in range(3)]

    assert [response.status_code for response in responses] == [200, 200, 429]
    refused = responses[-1]
    assert refused.headers["content-type"] == PROBLEM_JSON
    assert refused.json()["type"] == "/problems/rate-limited"
    assert 0 < int(refused.headers["retry-after"]) <= 60


async def test_reads_and_writes_are_counted_apart(
    client: httpx.AsyncClient, limiter: TwoPerWindow
) -> None:
    user = await _user()
    headers = await _signed_in(user)

    reads = [(await client.get(ME, headers=headers)).status_code for _ in range(2)]
    writes = [(await client.patch(ME, json={}, headers=headers)).status_code for _ in range(2)]
    third_read = await client.get(ME, headers=headers)
    third_write = await client.patch(ME, json={}, headers=headers)

    assert reads == [200, 200]
    assert writes == [200, 200]
    assert [third_read.status_code, third_write.status_code] == [429, 429]
    assert limiter.keys.count(f"user_reads:{user.id}") == 3
    assert limiter.keys.count(f"user_writes:{user.id}") == 3


async def test_one_request_counts_once_for_the_user_and_once_for_the_workspace(
    client: httpx.AsyncClient, limiter: TwoPerWindow
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)

    response = await client.get(f"{WORKSPACES}/{workspace_id}", headers=await _signed_in(owner))

    assert response.status_code == 200
    assert limiter.keys == [f"user_reads:{owner.id}", f"workspace_actions:{workspace_id}"]


async def test_members_share_the_workspace_budget(
    client: httpx.AsyncClient, limiter: TwoPerWindow
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    owner_headers = await _signed_in(owner)
    member_headers = await _signed_in(member)
    path = f"{WORKSPACES}/{workspace_id}"

    with structlog.testing.capture_logs() as records:
        statuses = [
            (await client.get(path, headers=headers)).status_code
            for headers in (owner_headers, member_headers, owner_headers, member_headers)
        ]

    assert statuses == [200, 200, 429, 429]
    assert _refusals(records) == [("workspace_action", "workspace")] * 2
    assert [(record["user_id"], record["workspace_id"]) for record in _refused_access(records)] == [
        (str(owner.id), str(workspace_id)),
        (str(member.id), str(workspace_id)),
    ]


async def test_refused_user_is_named_in_the_access_log(
    client: httpx.AsyncClient, limiter: TwoPerWindow
) -> None:
    user = await _user()
    headers = await _signed_in(user)

    with structlog.testing.capture_logs() as records:
        for _ in range(3):
            await client.get(ME, headers=headers)

    assert _refusals(records) == [("read_request", "user")]
    assert [record["user_id"] for record in _refused_access(records)] == [str(user.id)]


async def test_stranger_does_not_spend_the_workspace_budget(
    client: httpx.AsyncClient, limiter: TwoPerWindow
) -> None:
    foreign = await _workspace(await _user("vera"))
    stranger = await _user()
    await _workspace(stranger)

    response = await client.get(f"{WORKSPACES}/{foreign}", headers=await _signed_in(stranger))

    assert response.status_code == 404
    assert limiter.keys == [f"user_reads:{stranger.id}"]


async def test_request_without_a_session_is_401_and_counts_nothing(
    client: httpx.AsyncClient, limiter: TwoPerWindow
) -> None:
    responses = [await client.get(ME) for _ in range(3)]

    assert [response.status_code for response in responses] == [401, 401, 401]
    assert limiter.keys == []


async def test_confirmation_and_reset_share_one_counter_per_address(
    client: httpx.AsyncClient, limiter: TwoPerWindow
) -> None:
    with structlog.testing.capture_logs() as records:
        first = await client.post(CONFIRM, json={"token": JUNK_TOKEN})
        second = await client.post(
            RESET, json={"token": JUNK_TOKEN, "password": "long enough password 1"}
        )
        third = await client.post(CONFIRM, json={"token": JUNK_TOKEN})

    assert [first.status_code, second.status_code, third.status_code] == [422, 422, 429]
    assert int(third.headers["retry-after"]) > 0
    assert _refusals(records) == [("token_attempt", "ip")]
    assert limiter.keys == ["token_ip:127.0.0.1"] * 3


async def test_each_address_has_its_own_token_counter(
    client: httpx.AsyncClient, other_address: httpx.AsyncClient, limiter: TwoPerWindow
) -> None:
    for _ in range(3):
        await client.post(CONFIRM, json={"token": JUNK_TOKEN})

    response = await other_address.post(CONFIRM, json={"token": JUNK_TOKEN})

    assert response.status_code == 422
    assert limiter.keys[-1] == "token_ip:198.51.100.7"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", ME, None),
        ("POST", CONFIRM, {"token": JUNK_TOKEN}),
    ],
    ids=["session", "token"],
)
async def test_limiter_outage_is_503(
    app: FastAPI,
    client: httpx.AsyncClient,
    dead_redis: Redis,
    method: str,
    path: str,
    body: dict[str, str] | None,
) -> None:
    headers = await _signed_in(await _user())
    app.dependency_overrides[get_rate_limiter] = lambda: RedisRateLimiter(
        client=dead_redis, operation_timeout_seconds=0.2
    )

    response = await client.request(method, path, json=body, headers=headers)

    assert response.status_code == 503


def test_every_endpoint_answering_401_documents_the_limits(app: FastAPI) -> None:
    undocumented = []
    for path, operations in app.openapi()["paths"].items():
        for method, operation in operations.items():
            responses = operation["responses"]
            if "401" not in responses:
                continue
            limited = "Retry-After" in responses.get("429", {}).get("description", "")
            unavailable = "rate limiter" in responses.get("503", {}).get("description", "").lower()
            if not (limited and unavailable):
                undocumented.append(f"{method.upper()} {path}")

    assert undocumented == []
