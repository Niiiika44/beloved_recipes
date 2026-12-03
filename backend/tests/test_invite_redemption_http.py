import json
import logging
import uuid
from datetime import UTC, datetime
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
from app.modules.identity.domain.invites import invite_token_hash
from app.modules.identity.infrastructure.models import Invite, Membership, User, Workspace
from app.modules.identity.infrastructure.redis_rate_limiter import RedisRateLimiter
from app.modules.identity.infrastructure.redis_session_store import RedisSessionStore
from app.modules.identity.routes.dependencies import get_rate_limiter

API = "/api/v1"
PREVIEW = f"{API}/invites/preview"
ACCEPT = f"{API}/invites/accept"
ME = f"{API}/users/me"
PREVIEW_FIELDS = {"workspace_name", "member_count", "inviter", "expires_at"}
WORKSPACE_FIELDS = {"id", "name", "theme", "role", "created_at"}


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


async def _workspace(owner: User, *members: User, name: str = "Дом") -> uuid.UUID:
    async with get_session_factory()() as session:
        workspace = Workspace(name=name)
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


async def _invite(client: httpx.AsyncClient, workspace_id: uuid.UUID, owner: User) -> str:
    response = await client.post(
        f"{API}/workspaces/{workspace_id}/invites", headers=await _signed_in(owner)
    )
    assert response.status_code == 201
    url: str = response.json()["url"]
    return url.split("#token=")[1]


async def _execute(statement: str, **params: Any) -> None:
    async with get_session_factory()() as session:
        await session.execute(text(statement), params)
        await session.commit()


async def _invite_row(token: str) -> Invite:
    async with get_session_factory()() as session:
        invite = await session.scalar(
            select(Invite).where(Invite.token_hash == invite_token_hash(token))
        )
    assert invite is not None
    return invite


async def _spoil(token: str, status: str) -> None:
    invite = await _invite_row(token)
    statements = {
        "used": "UPDATE invites SET used_at = now() WHERE id = :id",
        "revoked": "UPDATE invites SET revoked_at = now() WHERE id = :id",
        "expired": "UPDATE invites SET expires_at = now() - interval '1 second' WHERE id = :id",
    }
    await _execute(statements[status], id=invite.id)


async def _members(workspace_id: uuid.UUID) -> int:
    async with get_session_factory()() as session:
        found = await session.scalar(
            select(func.count())
            .select_from(Membership)
            .where(Membership.workspace_id == workspace_id)
        )
    return int(found or 0)


async def _add_members(workspace_id: uuid.UUID, count: int) -> None:
    for index in range(count):
        member = await _user(f"guest{index}")
        await _execute(
            "INSERT INTO memberships (user_id, workspace_id, role) VALUES (:u, :w, 'member')",
            u=member.id,
            w=workspace_id,
        )


def _without_request(body: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key not in {"request_id", "instance"}}


async def test_preview_needs_no_session_and_shows_the_invite(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner, await _user("boris"), name="Тайная кухня")
    token = await _invite(client, workspace_id, owner)

    response = await client.post(PREVIEW, json={"token": token})

    body = response.json()
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert set(body) == PREVIEW_FIELDS
    assert body["workspace_name"] == "Тайная кухня"
    assert body["member_count"] == 2
    assert body["inviter"] == {"nickname": owner.nickname, "display_name": owner.display_name}
    invite = await _invite_row(token)
    assert datetime.fromisoformat(body["expires_at"]) == invite.expires_at


async def test_preview_of_an_invite_by_a_deleted_author_has_no_inviter(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    author = await _user("boris")
    workspace_id = await _workspace(owner, author)
    token = await _invite(client, workspace_id, author)
    await _execute("DELETE FROM users WHERE id = :id", id=author.id)

    response = await client.post(PREVIEW, json={"token": token})

    assert response.status_code == 200
    assert response.json()["inviter"] is None
    assert response.json()["member_count"] == 1


@pytest.mark.parametrize("path", [PREVIEW, ACCEPT], ids=["preview", "accept"])
@pytest.mark.parametrize("token", ["short", "A" * 43], ids=["malformed", "unknown"])
async def test_malformed_and_unknown_tokens_look_the_same(
    client: httpx.AsyncClient, path: str, token: str
) -> None:
    headers = await _signed_in(await _user("boris"))

    response = await client.post(path, json={"token": token}, headers=headers)
    reference = await client.post(path, json={"token": "B" * 43}, headers=headers)

    assert response.status_code == 404
    assert response.json()["type"] == "/problems/invite-not-found"
    assert _without_request(response.json()) == _without_request(reference.json())


@pytest.mark.parametrize("path", [PREVIEW, ACCEPT], ids=["preview", "accept"])
@pytest.mark.parametrize(
    "body",
    [{}, {"token": None}, {"token": "A" * 65}, {"token": "A" * 43, "invite_id": "x"}, ["A" * 43]],
    ids=["no_token", "null_token", "too_long", "unknown_field", "array"],
)
async def test_malformed_body_is_422(client: httpx.AsyncClient, path: str, body: Any) -> None:
    headers = await _signed_in(await _user("boris"))

    response = await client.post(path, json=body, headers=headers)

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/validation-error"


@pytest.mark.parametrize("path", [PREVIEW, ACCEPT], ids=["preview", "accept"])
async def test_non_json_body_is_rejected(client: httpx.AsyncClient, path: str) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)
    guest = await _user("boris")

    response = await client.post(
        path,
        content=json.dumps({"token": token}),
        headers={**(await _signed_in(guest)), "Content-Type": "text/plain"},
    )

    assert response.status_code == 422
    assert await _members(workspace_id) == 1


@pytest.mark.parametrize("path", [PREVIEW, ACCEPT], ids=["preview", "accept"])
@pytest.mark.parametrize(
    ("status", "code", "problem"),
    [
        ("used", 409, "invite-used"),
        ("revoked", 422, "invite-revoked"),
        ("expired", 422, "invite-expired"),
    ],
)
async def test_spoiled_invite_answers_with_its_own_problem(
    client: httpx.AsyncClient, path: str, status: str, code: int, problem: str
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)
    await _spoil(token, status)

    response = await client.post(
        path, json={"token": token}, headers=await _signed_in(await _user("boris"))
    )

    assert response.status_code == code
    assert response.json()["type"] == f"/problems/{problem}"
    assert await _members(workspace_id) == 1


async def test_guest_joins_the_workspace(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)
    guest = await _user("boris")
    headers = await _signed_in(guest)

    response = await client.post(ACCEPT, json={"token": token}, headers=headers)

    body = response.json()
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert set(body) == WORKSPACE_FIELDS
    assert body["id"] == str(workspace_id)
    assert body["name"] == "Дом"
    assert body["role"] == "member"
    me = await client.get(ME, headers=headers)
    assert me.json()["workspace"] == {"id": str(workspace_id), "name": "Дом", "role": "member"}
    invite = await _invite_row(token)
    assert invite.used_by == guest.id
    assert invite.used_at is not None


async def test_joined_member_can_read_the_workspace(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)
    guest = await _user("boris")
    headers = await _signed_in(guest)
    joined = await client.post(ACCEPT, json={"token": token}, headers=headers)

    response = await client.get(f"{API}/workspaces/{workspace_id}", headers=headers)

    assert response.status_code == 200
    assert response.json() == joined.json()


async def test_accepting_again_answers_the_same_without_a_second_audit(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)
    headers = await _signed_in(await _user("boris"))
    first = await client.post(ACCEPT, json={"token": token}, headers=headers)

    with structlog.testing.capture_logs() as records:
        second = await client.post(ACCEPT, json={"token": token}, headers=headers)

    assert second.status_code == 200
    assert second.json() == first.json()
    assert [record for record in records if record["event"].startswith("audit.")] == []


async def test_member_following_another_link_keeps_it_unused(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    token = await _invite(client, workspace_id, owner)

    response = await client.post(ACCEPT, json={"token": token}, headers=await _signed_in(member))

    assert response.status_code == 200
    assert response.json()["role"] == "member"
    assert (await _invite_row(token)).used_at is None


async def test_member_of_another_workspace_must_leave_first(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)
    elsewhere = await _user("dima")
    await _workspace(elsewhere)

    response = await client.post(ACCEPT, json={"token": token}, headers=await _signed_in(elsewhere))

    assert response.status_code == 409
    assert response.json()["type"] == "/problems/already-in-workspace"
    assert (await _invite_row(token)).used_at is None


async def test_used_link_does_not_let_a_second_person_in(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)
    first = await _user("boris")
    await client.post(ACCEPT, json={"token": token}, headers=await _signed_in(first))

    response = await client.post(
        ACCEPT, json={"token": token}, headers=await _signed_in(await _user("clara"))
    )

    assert response.status_code == 409
    assert response.json()["type"] == "/problems/invite-used"
    assert await _members(workspace_id) == 2
    assert (await _invite_row(token)).used_by == first.id


async def test_full_workspace_keeps_the_link_for_later(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)
    await _add_members(workspace_id, 9)

    response = await client.post(
        ACCEPT, json={"token": token}, headers=await _signed_in(await _user("late"))
    )

    body = response.json()
    assert response.status_code == 409
    assert body["type"] == "/problems/quota-exceeded"
    assert (body["quota"], body["limit"]) == ("members", 10)
    assert (await _invite_row(token)).used_at is None
    assert await _members(workspace_id) == 10


async def test_accept_without_session_is_401(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)

    response = await client.post(ACCEPT, json={"token": token})

    assert response.status_code == 401
    assert (await _invite_row(token)).used_at is None


async def test_accept_without_nickname_is_403(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)

    response = await client.post(
        ACCEPT, json={"token": token}, headers=await _signed_in(await _user(nickname=None))
    )

    assert response.status_code == 403
    assert response.json()["type"] == "/problems/nickname-required"
    assert (await _invite_row(token)).used_at is None


async def test_eleventh_attempt_from_one_address_is_rate_limited(
    client: httpx.AsyncClient,
) -> None:
    headers = await _signed_in(await _user("boris"))
    for index in range(10):
        path = PREVIEW if index % 2 else ACCEPT
        assert (
            await client.post(path, json={"token": "A" * 43}, headers=headers)
        ).status_code == 404

    with structlog.testing.capture_logs() as records:
        response = await client.post(PREVIEW, json={"token": "A" * 43})

    assert response.status_code == 429
    assert response.json()["type"] == "/problems/rate-limited"
    assert 0 < int(response.headers["retry-after"]) <= 60
    assert {
        "event": "security.rate_limited",
        "action": "invite_redeem",
        "scope": "ip",
        "log_level": "warning",
    } in records


async def test_rate_limited_accept_does_not_join(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)
    await get_redis().set("rate_limit:invite_redeem_ip:127.0.0.1", 10, ex=60)

    response = await client.post(
        ACCEPT, json={"token": token}, headers=await _signed_in(await _user("boris"))
    )

    assert response.status_code == 429
    assert (await _invite_row(token)).used_at is None
    assert await _members(workspace_id) == 1


async def test_rate_limiter_outage_is_503(
    app: FastAPI, client: httpx.AsyncClient, dead_redis: Redis
) -> None:
    app.dependency_overrides[get_rate_limiter] = lambda: RedisRateLimiter(
        client=dead_redis, operation_timeout_seconds=0.2
    )

    response = await client.post(PREVIEW, json={"token": "A" * 43})

    assert response.status_code == 503


async def test_joining_is_audited_and_refusals_are_security_events(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    token = await _invite(client, workspace_id, owner)
    guest = await _user("boris")
    headers = await _signed_in(guest)

    with structlog.testing.capture_logs() as records:
        await client.post(PREVIEW, json={"token": "short"})
        await client.post(ACCEPT, json={"token": token}, headers=headers)
        await client.post(PREVIEW, json={"token": token})

    invite = await _invite_row(token)
    assert {
        "event": "audit.member_joined",
        "workspace_id": str(workspace_id),
        "user_id": str(guest.id),
        "invite_id": str(invite.id),
        "log_level": "info",
    } in records
    rejected = [
        (record["user_id"], record["reason"])
        for record in records
        if record["event"] == "security.invite_rejected"
    ]
    assert rejected == [(None, "malformed"), (None, "used")]


async def test_invite_token_never_reaches_the_logs(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    caplog.set_level(logging.DEBUG)

    with structlog.testing.capture_logs() as records:
        token = await _invite(client, workspace_id, owner)
        await client.post(PREVIEW, json={"token": token})
        await client.post(ACCEPT, json={"token": token}, headers=await _signed_in(await _user("b")))
        await client.post(ACCEPT, json={"token": token}, headers=await _signed_in(await _user("c")))
        await client.post(PREVIEW, json={"token": token + "x"})

    everything = repr(records) + caplog.text
    assert token not in everything
    assert token[:20] not in everything


def test_openapi_documents_preview_and_accept(app: FastAPI) -> None:
    schema = app.openapi()
    preview = schema["paths"][PREVIEW]["post"]
    accept = schema["paths"][ACCEPT]["post"]
    request_ref = preview["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    request_schema = schema["components"]["schemas"][request_ref.rsplit("/", 1)[1]]

    assert preview["summary"]
    assert accept["summary"]
    assert preview["tags"] == accept["tags"] == ["invites"]
    assert {"200", "404", "409", "422", "429", "503"} <= set(preview["responses"])
    assert {"200", "401", "403", "404", "409", "422", "429", "503"} <= set(accept["responses"])
    assert request_schema["properties"]["token"]["maxLength"] == 64
    assert request_schema["additionalProperties"] is False
    preview_ref = preview["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    preview_schema = schema["components"]["schemas"][preview_ref.rsplit("/", 1)[1]]
    assert set(preview_schema["properties"]) == PREVIEW_FIELDS
