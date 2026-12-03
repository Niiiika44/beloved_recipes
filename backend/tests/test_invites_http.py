import asyncio
import hashlib
import json
import logging
import re
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import structlog
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.redis import get_redis
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.infrastructure.models import Invite, Membership, User, Workspace
from app.modules.identity.infrastructure.redis_rate_limiter import RedisRateLimiter
from app.modules.identity.infrastructure.redis_session_store import RedisSessionStore
from app.modules.identity.routes.dependencies import get_rate_limiter

WORKSPACES = "/api/v1/workspaces"
PROBLEM_JSON = "application/problem+json"
INVITE_FIELDS = {"id", "created_by", "created_at", "expires_at"}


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


def _invites(workspace_id: uuid.UUID) -> str:
    return f"{WORKSPACES}/{workspace_id}/invites"


async def _create(
    client: httpx.AsyncClient, workspace_id: uuid.UUID, headers: dict[str, str]
) -> httpx.Response:
    return await client.post(_invites(workspace_id), headers=headers)


async def _created(
    client: httpx.AsyncClient, workspace_id: uuid.UUID, headers: dict[str, str]
) -> dict[str, Any]:
    response = await _create(client, workspace_id, headers)
    assert response.status_code == 201
    body: dict[str, Any] = response.json()
    return body


async def _revoke(
    client: httpx.AsyncClient, workspace_id: uuid.UUID, invite_id: str, headers: dict[str, str]
) -> httpx.Response:
    return await client.delete(f"{_invites(workspace_id)}/{invite_id}", headers=headers)


async def _rows() -> list[Any]:
    async with get_session_factory()() as session:
        result = await session.execute(select(Invite).order_by(Invite.created_at))
        return list(result.scalars())


async def _row(invite_id: str) -> Invite:
    async with get_session_factory()() as session:
        invite = await session.get(Invite, uuid.UUID(invite_id))
    assert invite is not None
    return invite


async def _count_invites() -> int:
    async with get_session_factory()() as session:
        found = await session.scalar(select(func.count()).select_from(Invite))
    return int(found or 0)


async def _execute(statement: str, **params: Any) -> None:
    async with get_session_factory()() as session:
        await session.execute(text(statement), params)
        await session.commit()


async def _limit_counter(workspace_id: uuid.UUID) -> str | None:
    value = await get_redis().get(f"rate_limit:invite_create:{workspace_id}")
    return None if value is None else str(value)


def _token(url: str) -> str:
    base = re.escape(get_settings().app.public_base_url)
    match = re.fullmatch(base + r"/invite#token=([A-Za-z0-9_-]{43})", url)
    assert match is not None, "link has an unexpected shape"
    return match.group(1)


def _without_request(body: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key not in {"request_id", "instance"}}


async def test_member_creates_a_one_time_link(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)

    response = await _create(client, workspace_id, await _signed_in(owner))

    body = response.json()
    assert response.status_code == 201
    assert set(body) == INVITE_FIELDS | {"url"}
    assert body["created_by"] == {"nickname": owner.nickname, "display_name": owner.display_name}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["location"] == f"{_invites(workspace_id)}/{body['id']}"
    created_at = datetime.fromisoformat(body["created_at"])
    assert datetime.fromisoformat(body["expires_at"]) - created_at == timedelta(days=7)
    token = _token(body["url"])
    stored = await _row(body["id"])
    assert stored.workspace_id == workspace_id
    assert stored.created_by == owner.id
    assert stored.token_hash == hashlib.sha256(token.encode()).digest()
    assert stored.created_at == created_at


async def test_location_names_the_invite_that_can_only_be_deleted(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    created = await _create(client, workspace_id, headers)

    response = await client.get(created.headers["location"], headers=headers)

    assert response.status_code == 405
    assert response.headers["allow"] == "DELETE"


@pytest.mark.parametrize(
    "request_body",
    [{}, {"content": "{}", "headers": {"Content-Type": "application/json"}}],
    ids=["no_body", "empty_object"],
)
async def test_body_may_be_absent_or_empty(
    client: httpx.AsyncClient, request_body: dict[str, Any]
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)

    response = await client.post(
        _invites(workspace_id),
        content=request_body.get("content"),
        headers={**headers, **request_body.get("headers", {})},
    )

    assert response.status_code == 201


@pytest.mark.parametrize(
    "body",
    [{"email": "guest@example.com"}, ["guest"], "guest"],
    ids=["unknown_field", "array", "string"],
)
async def test_unexpected_body_is_422(client: httpx.AsyncClient, body: Any) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)

    response = await client.post(_invites(workspace_id), headers=headers, json=body)

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/validation-error"
    assert await _count_invites() == 0


async def test_non_json_body_is_rejected(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)

    response = await client.post(
        _invites(workspace_id),
        headers={**headers, "Content-Type": "text/plain"},
        content=json.dumps({}),
    )

    assert response.status_code == 422
    assert await _count_invites() == 0


@pytest.mark.parametrize("role", ["owner", "member"])
async def test_any_member_may_invite(client: httpx.AsyncClient, role: str) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    inviter = owner if role == "owner" else member

    body = await _created(client, workspace_id, await _signed_in(inviter))

    assert body["created_by"]["nickname"] == inviter.nickname


async def test_eleventh_active_invite_exceeds_the_quota(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    for _ in range(10):
        await _created(client, workspace_id, headers)

    response = await _create(client, workspace_id, headers)

    body = response.json()
    assert response.status_code == 409
    assert response.headers["content-type"] == PROBLEM_JSON
    assert body["type"] == "/problems/quota-exceeded"
    assert (body["quota"], body["limit"]) == ("invites", 10)
    assert await _count_invites() == 10


async def test_revoking_an_invite_frees_its_slot(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    created = [await _created(client, workspace_id, headers) for _ in range(10)]

    await _revoke(client, workspace_id, created[0]["id"], headers)
    response = await _create(client, workspace_id, headers)

    assert response.status_code == 201


async def test_full_workspace_cannot_invite(client: httpx.AsyncClient) -> None:
    owner = await _user()
    members = [await _user(f"guest{index}") for index in range(9)]
    workspace_id = await _workspace(owner, *members)

    response = await _create(client, workspace_id, await _signed_in(owner))

    body = response.json()
    assert response.status_code == 409
    assert body["type"] == "/problems/quota-exceeded"
    assert (body["quota"], body["limit"]) == ("members", 10)
    assert await _count_invites() == 0


async def test_twenty_first_creation_in_a_day_is_rate_limited(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    await get_redis().set(f"rate_limit:invite_create:{workspace_id}", 20, ex=86400)

    with structlog.testing.capture_logs() as records:
        response = await _create(client, workspace_id, headers)

    assert response.status_code == 429
    assert response.json()["type"] == "/problems/rate-limited"
    assert 0 < int(response.headers["retry-after"]) <= 86400
    assert await _count_invites() == 0
    assert {
        "event": "security.rate_limited",
        "action": "invite_create",
        "scope": "workspace",
        "log_level": "warning",
    } in records


async def test_twentieth_creation_still_passes(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    await get_redis().set(f"rate_limit:invite_create:{workspace_id}", 19, ex=86400)

    response = await _create(client, workspace_id, await _signed_in(owner))

    assert response.status_code == 201
    assert await _limit_counter(workspace_id) == "20"


async def test_limit_is_counted_per_workspace(client: httpx.AsyncClient) -> None:
    busy = await _workspace(await _user())
    owner = await _user("boris")
    quiet = await _workspace(owner)
    await get_redis().set(f"rate_limit:invite_create:{busy}", 20, ex=86400)

    response = await _create(client, quiet, await _signed_in(owner))

    assert response.status_code == 201


async def test_refusal_by_quota_spends_an_attempt(client: httpx.AsyncClient) -> None:
    owner = await _user()
    members = [await _user(f"guest{index}") for index in range(9)]
    workspace_id = await _workspace(owner, *members)

    await _create(client, workspace_id, await _signed_in(owner))

    assert await _limit_counter(workspace_id) == "1"


async def test_outsider_does_not_reach_the_workspace_limit(client: httpx.AsyncClient) -> None:
    workspace_id = await _workspace(await _user())

    response = await _create(client, workspace_id, await _signed_in(await _user("boris")))

    assert response.status_code == 404
    assert await _limit_counter(workspace_id) is None


async def test_parallel_creations_for_the_last_slot_make_one_invite(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    for _ in range(9):
        await _created(client, workspace_id, headers)

    responses = await asyncio.gather(*(_create(client, workspace_id, headers) for _ in range(3)))

    assert Counter(response.status_code for response in responses) == {201: 1, 409: 2}
    assert await _count_invites() == 10


async def test_active_invites_are_listed_newest_first_without_links(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    first = await _created(client, workspace_id, await _signed_in(owner))
    second = await _created(client, workspace_id, await _signed_in(member))
    revoked = await _created(client, workspace_id, await _signed_in(owner))
    await _revoke(client, workspace_id, revoked["id"], await _signed_in(owner))

    response = await client.get(_invites(workspace_id), headers=await _signed_in(member))

    body = response.json()
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert set(body) == {"items"}
    assert [item["id"] for item in body["items"]] == [second["id"], first["id"]]
    assert all(set(item) == INVITE_FIELDS for item in body["items"])
    assert body["items"][1] == {key: first[key] for key in INVITE_FIELDS}
    for created in (first, second):
        assert _token(created["url"]) not in response.text


async def test_expired_and_used_invites_are_not_listed(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    expired = await _created(client, workspace_id, headers)
    used = await _created(client, workspace_id, headers)
    await _execute(
        "UPDATE invites SET expires_at = now() - interval '1 second' WHERE id = :id",
        id=uuid.UUID(expired["id"]),
    )
    await _execute(
        "UPDATE invites SET used_at = now(), used_by = :user WHERE id = :id",
        id=uuid.UUID(used["id"]),
        user=owner.id,
    )

    response = await client.get(_invites(workspace_id), headers=headers)

    assert response.json() == {"items": []}


async def test_invite_of_a_deleted_author_shows_no_author(client: httpx.AsyncClient) -> None:
    owner = await _user()
    author = await _user("boris")
    workspace_id = await _workspace(owner, author)
    created = await _created(client, workspace_id, await _signed_in(author))
    await _execute("DELETE FROM users WHERE id = :id", id=author.id)

    response = await client.get(_invites(workspace_id), headers=await _signed_in(owner))

    [item] = response.json()["items"]
    assert item["id"] == created["id"]
    assert item["created_by"] is None


async def test_member_revokes_an_invite_of_another_member(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    created = await _created(client, workspace_id, await _signed_in(owner))

    response = await _revoke(client, workspace_id, created["id"], await _signed_in(member))

    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert (await _row(created["id"])).revoked_at is not None
    listed = await client.get(_invites(workspace_id), headers=await _signed_in(owner))
    assert listed.json() == {"items": []}


async def test_revoking_again_is_204_and_keeps_the_first_stamp(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    created = await _created(client, workspace_id, headers)
    await _revoke(client, workspace_id, created["id"], headers)
    first_stamp = (await _row(created["id"])).revoked_at

    response = await _revoke(client, workspace_id, created["id"], headers)

    assert response.status_code == 204
    assert (await _row(created["id"])).revoked_at == first_stamp


async def test_expired_invite_is_revoked(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    created = await _created(client, workspace_id, headers)
    await _execute(
        "UPDATE invites SET expires_at = now() - interval '1 second' WHERE id = :id",
        id=uuid.UUID(created["id"]),
    )

    response = await _revoke(client, workspace_id, created["id"], headers)

    assert response.status_code == 204
    assert (await _row(created["id"])).revoked_at is not None


async def test_used_invite_cannot_be_revoked(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    created = await _created(client, workspace_id, headers)
    await _execute(
        "UPDATE invites SET used_at = now(), used_by = :user WHERE id = :id",
        id=uuid.UUID(created["id"]),
        user=owner.id,
    )

    response = await _revoke(client, workspace_id, created["id"], headers)

    assert response.status_code == 409
    assert response.json()["type"] == "/problems/invite-used"
    assert (await _row(created["id"])).revoked_at is None


async def test_unknown_invite_is_404(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)

    response = await _revoke(client, workspace_id, str(uuid.uuid7()), await _signed_in(owner))

    assert response.status_code == 404
    assert response.json()["type"] == "/problems/invite-not-found"


async def test_invite_of_another_workspace_looks_like_a_missing_one(
    client: httpx.AsyncClient,
) -> None:
    stranger = await _user("boris")
    foreign_workspace = await _workspace(stranger)
    foreign = await _created(client, foreign_workspace, await _signed_in(stranger))
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)

    to_foreign = await _revoke(client, workspace_id, foreign["id"], headers)
    to_missing = await _revoke(client, workspace_id, str(uuid.uuid7()), headers)

    assert to_foreign.status_code == 404
    assert _without_request(to_foreign.json()) == _without_request(to_missing.json())
    assert (await _row(foreign["id"])).revoked_at is None


@pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
async def test_foreign_workspace_looks_like_a_missing_one(
    client: httpx.AsyncClient, method: str
) -> None:
    stranger = await _user("boris")
    foreign = await _workspace(stranger)
    invite = await _created(client, foreign, await _signed_in(stranger))
    headers = await _signed_in(await _user())
    suffix = f"/{invite['id']}" if method == "DELETE" else ""

    to_foreign = await client.request(method, _invites(foreign) + suffix, headers=headers)
    to_missing = await client.request(method, _invites(uuid.uuid7()) + suffix, headers=headers)

    assert to_foreign.status_code == 404
    assert to_foreign.json()["type"] == "/problems/workspace-not-found"
    assert _without_request(to_foreign.json()) == _without_request(to_missing.json())
    assert (await _row(invite["id"])).revoked_at is None
    assert await _count_invites() == 1


async def test_removed_member_can_no_longer_manage_invites(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    headers = await _signed_in(member)
    created = await _created(client, workspace_id, headers)
    await _execute("DELETE FROM memberships WHERE user_id = :id", id=member.id)

    revoked = await _revoke(client, workspace_id, created["id"], headers)
    listed = await client.get(_invites(workspace_id), headers=headers)
    another = await _create(client, workspace_id, headers)

    assert [revoked.status_code, listed.status_code, another.status_code] == [404, 404, 404]
    assert (await _row(created["id"])).revoked_at is None


async def test_malformed_invite_id_is_422(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)

    response = await _revoke(client, workspace_id, "not-a-uuid", await _signed_in(owner))

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["errors"]] == [["path", "invite_id"]]


@pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
async def test_anonymous_request_is_401(client: httpx.AsyncClient, method: str) -> None:
    workspace_id = await _workspace(await _user())
    suffix = f"/{uuid.uuid7()}" if method == "DELETE" else ""

    response = await client.request(method, _invites(workspace_id) + suffix)

    assert response.status_code == 401
    assert await _count_invites() == 0


async def test_member_without_nickname_is_403(client: httpx.AsyncClient) -> None:
    nameless = await _user(nickname=None)
    workspace_id = await _workspace(await _user(), nameless)

    response = await _create(client, workspace_id, await _signed_in(nameless))

    assert response.status_code == 403
    assert response.json()["type"] == "/problems/nickname-required"
    assert await _count_invites() == 0


async def test_rate_limiter_outage_is_503_and_creates_nothing(
    app: FastAPI, client: httpx.AsyncClient, dead_redis: Redis
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    app.dependency_overrides[get_rate_limiter] = lambda: RedisRateLimiter(
        client=dead_redis, operation_timeout_seconds=0.2
    )

    response = await _create(client, workspace_id, headers)

    assert response.status_code == 503
    assert await _count_invites() == 0


async def test_creation_and_revocation_are_audited_with_ids(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)

    with structlog.testing.capture_logs() as records:
        created = await _created(client, workspace_id, headers)
        await _revoke(client, workspace_id, created["id"], headers)
        await _revoke(client, workspace_id, created["id"], headers)

    audit = [record for record in records if record["event"].startswith("audit.")]
    expected = {
        "workspace_id": str(workspace_id),
        "user_id": str(owner.id),
        "invite_id": created["id"],
        "log_level": "info",
    }
    assert audit == [
        {"event": "audit.invite_created", **expected},
        {"event": "audit.invite_revoked", **expected},
    ]


async def test_refused_actions_are_not_audited(client: httpx.AsyncClient) -> None:
    owner = await _user()
    members = [await _user(f"guest{index}") for index in range(9)]
    workspace_id = await _workspace(owner, *members)
    headers = await _signed_in(owner)

    with structlog.testing.capture_logs() as records:
        await _create(client, workspace_id, headers)
        await _revoke(client, workspace_id, str(uuid.uuid7()), headers)

    assert [record for record in records if record["event"].startswith("audit.")] == []


async def test_invite_link_never_reaches_the_logs(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    caplog.set_level(logging.DEBUG)

    with structlog.testing.capture_logs() as records:
        created = await _created(client, workspace_id, headers)
        await client.get(_invites(workspace_id), headers=headers)
        await _revoke(client, workspace_id, created["id"], headers)

    everything = repr(records) + caplog.text
    assert _token(created["url"]) not in everything
    assert "#token=" not in everything
    assert [row.token_hash for row in await _rows()] == [
        hashlib.sha256(_token(created["url"]).encode()).digest()
    ]


def test_openapi_documents_invite_creation(app: FastAPI) -> None:
    operation = app.openapi()["paths"][f"{WORKSPACES}/{{workspace_id}}/invites"]["post"]

    assert operation["summary"]
    assert operation["tags"] == ["workspaces"]
    assert {"201", "401", "403", "404", "409", "422", "429", "503"} <= set(operation["responses"])
    assert operation["requestBody"].get("required", False) is False


def test_openapi_documents_invite_listing(app: FastAPI) -> None:
    operation = app.openapi()["paths"][f"{WORKSPACES}/{{workspace_id}}/invites"]["get"]

    assert operation["summary"]
    assert {"200", "401", "403", "404", "422"} <= set(operation["responses"])
    schema = app.openapi()["components"]["schemas"]["InviteResponse"]
    assert set(schema["properties"]) == INVITE_FIELDS


def test_openapi_documents_invite_revocation(app: FastAPI) -> None:
    path = f"{WORKSPACES}/{{workspace_id}}/invites/{{invite_id}}"
    operation = app.openapi()["paths"][path]["delete"]

    assert operation["summary"]
    assert {"204", "401", "403", "404", "409", "422"} <= set(operation["responses"])
    assert [parameter["name"] for parameter in operation["parameters"]] == [
        "invite_id",
        "workspace_id",
    ]
