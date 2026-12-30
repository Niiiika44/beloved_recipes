import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import httpx
import pytest
import structlog
from fastapi import Depends, FastAPI, Response
from sqlalchemy import func, select, update

from app.api.idempotency import IDEMPOTENCY_RESPONSES
from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.idempotency import (
    IDEMPOTENCY_MAX_STORED_BODY,
    IdempotencyClaim,
    StoredIdempotencyDTO,
    request_fingerprint,
)
from app.core.idempotency_models import IdempotencyKey
from app.core.idempotency_store import claim, find
from app.core.redis import get_redis
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.infrastructure.models import Invite, Membership, User, Workspace
from app.modules.identity.infrastructure.redis_session_store import RedisSessionStore
from app.modules.identity.routes.dependencies import get_idempotent_uow
from app.modules.identity.service.ports.unit_of_work import UnitOfWork

API = "/api/v1"
WORKSPACES = f"{API}/workspaces"
ME = f"{API}/users/me"
ACCEPT = f"{API}/invites/accept"
SIZED = f"{API}/_sized"
HEADERS_ROUTE = f"{API}/_headers"
KEY = "Idempotency-Key"
JSON = {"content-type": "application/json"}
PROBLEM_JSON = "application/problem+json"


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


async def _count(model: type[Any], **where: Any) -> int:
    async with get_session_factory()() as session:
        query = select(func.count()).select_from(model)
        for name, value in where.items():
            query = query.where(getattr(model, name) == value)
        return int(await session.scalar(query) or 0)


async def _name(workspace_id: uuid.UUID) -> str:
    async with get_session_factory()() as session:
        workspace = await session.get(Workspace, workspace_id)
    assert workspace is not None
    return workspace.name


async def _claimed_by_hand(
    user: User, key: str, method: str, path: str, body: bytes, age: timedelta
) -> None:
    fingerprint = request_fingerprint(method, path, body)
    async with get_session_factory()() as session:
        await claim(session, IdempotencyClaim(user_id=user.id, key=key, fingerprint=fingerprint))
        await session.execute(
            update(IdempotencyKey)
            .where(IdempotencyKey.key == key)
            .values(created_at=func.now() - age)
        )
        await session.commit()


@pytest.fixture
def extra_routes(app: FastAPI) -> None:
    async def sized(size: int, uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)]) -> Response:
        async with uow:
            await uow.commit()
        return Response(content=b"x" * size, media_type="text/plain")

    async def with_headers(uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)]) -> Response:
        async with uow:
            await uow.commit()
        return Response(
            status_code=201,
            content=b"{}",
            media_type="application/json",
            headers={"Location": "/w/1", "X-Debug": "inner", "Set-Cookie": "trace=1; Path=/"},
        )

    app.add_api_route(SIZED + "/{size}", sized, methods=["POST"])
    app.add_api_route(HEADERS_ROUTE, with_headers, methods=["POST"])


async def test_repeated_creation_replays_the_first_answer(client: httpx.AsyncClient) -> None:
    headers = {**await _signed_in(await _user()), KEY: "create-1"}

    first = await client.post(WORKSPACES, json={"name": "Кухня"}, headers=headers)
    again = await client.post(WORKSPACES, json={"name": "Кухня"}, headers=headers)

    assert (first.status_code, again.status_code) == (201, 201)
    assert again.content == first.content
    assert again.headers["location"] == first.headers["location"]
    assert again.headers["idempotent-replayed"] == "true"
    assert "idempotent-replayed" not in first.headers
    assert again.headers["x-request-id"] != first.headers["x-request-id"]
    assert again.headers["cache-control"] == "no-store"
    assert again.headers["x-content-type-options"] == "nosniff"
    assert await _count(Workspace, name="Кухня") == 1


async def test_repeat_without_a_key_runs_again(client: httpx.AsyncClient) -> None:
    headers = await _signed_in(await _user())

    await client.post(WORKSPACES, json={"name": "Кухня"}, headers=headers)
    again = await client.post(WORKSPACES, json={"name": "Кухня"}, headers=headers)

    assert again.status_code == 409
    assert again.json()["type"] == "/problems/already-in-workspace"
    assert await _count(IdempotencyKey) == 0


async def test_repeated_invite_creation_is_refused_and_keeps_no_token(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = {**await _signed_in(owner), KEY: "invite-1"}

    first = await client.post(f"{WORKSPACES}/{workspace_id}/invites", headers=headers)
    again = await client.post(f"{WORKSPACES}/{workspace_id}/invites", headers=headers)

    assert first.status_code == 201
    assert again.status_code == 409
    assert again.json()["type"] == "/problems/request-already-applied"
    assert await _count(Invite, workspace_id=workspace_id) == 1
    token = first.json()["url"].split("#token=")[1]
    async with get_session_factory()() as session:
        row = (await session.execute(select(IdempotencyKey))).scalar_one()
    assert (row.response_status, row.response_body) == (201, None)
    assert token not in str(row.response_headers)


async def test_repeated_removal_replays_204_and_a_plain_repeat_is_404(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    headers = await _signed_in(owner)
    path = f"{WORKSPACES}/{workspace_id}/members/{member.id}"

    first = await client.delete(path, headers={**headers, KEY: "remove-1"})
    again = await client.delete(path, headers={**headers, KEY: "remove-1"})
    plain = await client.delete(path, headers=headers)

    assert (first.status_code, again.status_code) == (204, 204)
    assert again.content == b""
    assert again.headers["idempotent-replayed"] == "true"
    assert plain.status_code == 404
    assert plain.json()["type"] == "/problems/member-not-found"


async def test_repeated_transfer_replays_200_and_a_plain_repeat_is_403(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    headers = await _signed_in(owner)
    path = f"{WORKSPACES}/{workspace_id}/owner"
    body = {"user_id": str(member.id)}

    first = await client.put(path, json=body, headers={**headers, KEY: "owner-1"})
    again = await client.put(path, json=body, headers={**headers, KEY: "owner-1"})
    plain = await client.put(path, json=body, headers=headers)

    assert (first.status_code, again.status_code) == (200, 200)
    assert again.json() == first.json()
    assert again.json()["role"] == "member"
    assert again.headers["idempotent-replayed"] == "true"
    assert plain.status_code == 403


async def test_same_key_with_another_body_is_refused_and_changes_nothing(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = {**await _signed_in(owner), KEY: "rename-1"}
    path = f"{WORKSPACES}/{workspace_id}"

    first = await client.patch(path, json={"name": "Кладовая"}, headers=headers)
    other = await client.patch(path, json={"name": "Погреб"}, headers=headers)

    assert first.status_code == 200
    assert other.status_code == 422
    assert other.headers["content-type"] == PROBLEM_JSON
    assert other.json()["type"] == "/problems/idempotency-key-reused"
    assert await _name(workspace_id) == "Кладовая"


async def test_same_key_on_another_path_is_refused(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    links = [
        (await client.post(f"{WORKSPACES}/{workspace_id}/invites", headers=headers)).json()
        for _ in range(2)
    ]
    keyed = {**headers, KEY: "revoke-1"}

    first = await client.delete(
        f"{WORKSPACES}/{workspace_id}/invites/{links[0]['id']}", headers=keyed
    )
    other = await client.delete(
        f"{WORKSPACES}/{workspace_id}/invites/{links[1]['id']}", headers=keyed
    )

    assert first.status_code == 204
    assert other.status_code == 422
    assert other.json()["type"] == "/problems/idempotency-key-reused"
    async with get_session_factory()() as session:
        second = await session.get(Invite, uuid.UUID(links[1]["id"]))
    assert second is not None
    assert second.revoked_at is None


async def test_failed_scenario_is_not_remembered_and_the_repeat_runs_again(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    members = [await _user(f"guest{index}") for index in range(8)]
    workspace_id = await _workspace(owner, *members)
    link = (
        await client.post(f"{WORKSPACES}/{workspace_id}/invites", headers=await _signed_in(owner))
    ).json()
    last = await _user("last")
    async with get_session_factory()() as session:
        session.add(
            Membership(user_id=last.id, workspace_id=workspace_id, role=WorkspaceRole.MEMBER)
        )
        await session.commit()
    joiner = await _user("vera")
    headers = {**await _signed_in(joiner), KEY: "join-1"}
    body = {"token": link["url"].split("#token=")[1]}

    refused = await client.post(ACCEPT, json=body, headers=headers)
    await client.delete(f"{WORKSPACES}/{workspace_id}/members/me", headers=await _signed_in(last))
    accepted = await client.post(ACCEPT, json=body, headers=headers)

    assert refused.status_code == 409
    assert refused.json()["type"] == "/problems/quota-exceeded"
    assert accepted.status_code == 200
    assert "idempotent-replayed" not in accepted.headers
    assert await _count(Membership, user_id=joiner.id) == 1


async def test_key_without_response_is_in_progress_and_nothing_runs(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    path = f"{WORKSPACES}/{workspace_id}"
    body = b'{"name":"Pantry"}'
    await _claimed_by_hand(owner, "rename-1", "PATCH", path, body, timedelta(seconds=5))

    response = await client.patch(
        path, content=body, headers={**await _signed_in(owner), **JSON, KEY: "rename-1"}
    )

    assert response.status_code == 409
    assert response.json()["type"] == "/problems/idempotency-key-in-progress"
    assert response.headers["retry-after"] == "1"
    assert await _name(workspace_id) == "Дом"


async def test_key_without_response_after_a_minute_is_already_applied(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    path = f"{WORKSPACES}/{workspace_id}"
    body = b'{"name":"Pantry"}'
    await _claimed_by_hand(owner, "rename-1", "PATCH", path, body, timedelta(minutes=2))

    response = await client.patch(
        path, content=body, headers={**await _signed_in(owner), **JSON, KEY: "rename-1"}
    )

    assert response.status_code == 409
    assert response.json()["type"] == "/problems/request-already-applied"
    assert await _name(workspace_id) == "Дом"


async def test_same_key_of_another_user_is_independent(client: httpx.AsyncClient) -> None:
    first = await client.patch(
        ME,
        json={"nickname": "first_cook"},
        headers={**await _signed_in(await _user(None)), KEY: "nick-1"},
    )
    second = await client.patch(
        ME,
        json={"nickname": "second_cook"},
        headers={**await _signed_in(await _user(None)), KEY: "nick-1"},
    )

    assert (first.status_code, second.status_code) == (200, 200)
    assert second.json()["nickname"] == "second_cook"
    assert "idempotent-replayed" not in second.headers


@pytest.mark.parametrize("key", ["has space", "x" * 256, ""], ids=["space", "too-long", "empty"])
async def test_malformed_key_is_refused_before_anything_changes(
    client: httpx.AsyncClient, key: str
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)

    response = await client.patch(
        f"{WORKSPACES}/{workspace_id}",
        json={"name": "Кладовая"},
        headers={**await _signed_in(owner), KEY: key},
    )

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/idempotency-key-invalid"
    assert await _name(workspace_id) == "Дом"
    assert await _count(IdempotencyKey) == 0


async def test_reads_ignore_the_key(client: httpx.AsyncClient) -> None:
    response = await client.get(ME, headers={**await _signed_in(await _user()), KEY: "read-1"})

    assert response.status_code == 200
    assert await _count(IdempotencyKey) == 0


async def test_key_does_not_replace_the_session(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)

    response = await client.patch(
        f"{WORKSPACES}/{workspace_id}", json={"name": "Кладовая"}, headers={KEY: "anon-1"}
    )

    assert response.status_code == 401
    assert await _count(IdempotencyKey) == 0


@pytest.mark.usefixtures("extra_routes")
@pytest.mark.parametrize(
    ("size", "replayed"),
    [(IDEMPOTENCY_MAX_STORED_BODY, True), (IDEMPOTENCY_MAX_STORED_BODY + 1, False)],
    ids=["at-the-limit", "over-the-limit"],
)
async def test_body_up_to_the_limit_is_kept_for_a_repeat(
    client: httpx.AsyncClient, size: int, replayed: bool
) -> None:
    headers = {**await _signed_in(await _user()), KEY: f"sized-{size}"}

    first = await client.post(f"{SIZED}/{size}", headers=headers)
    again = await client.post(f"{SIZED}/{size}", headers=headers)

    assert first.status_code == 200
    assert len(first.content) == size
    if replayed:
        assert (again.status_code, again.content) == (200, first.content)
    else:
        assert again.status_code == 409
        assert again.json()["type"] == "/problems/request-already-applied"


@pytest.mark.usefixtures("extra_routes")
async def test_replay_carries_only_safe_headers(client: httpx.AsyncClient) -> None:
    headers = {**await _signed_in(await _user()), KEY: "headers-1"}

    first = await client.post(HEADERS_ROUTE, headers=headers)
    again = await client.post(HEADERS_ROUTE, headers=headers)

    assert "set-cookie" in first.headers
    assert first.headers["x-debug"] == "inner"
    assert again.status_code == 201
    assert again.headers["location"] == "/w/1"
    assert again.headers["content-type"] == "application/json"
    assert "set-cookie" not in again.headers
    assert "x-debug" not in again.headers


@pytest.mark.usefixtures("extra_routes")
async def test_failed_save_still_delivers_the_answer(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*args: object) -> None:
        raise ConnectionError("database blinked")

    monkeypatch.setattr("app.api.idempotency_middleware.save_response", broken)
    headers = {**await _signed_in(await _user()), KEY: "lost-1"}

    with structlog.testing.capture_logs() as records:
        first = await client.post(f"{SIZED}/3", headers=headers)
    again = await client.post(f"{SIZED}/3", headers=headers)

    assert (first.status_code, first.content) == (200, b"xxx")
    assert [r["log_level"] for r in records if r["event"] == "idempotency.response_not_saved"] == [
        "warning"
    ]
    assert again.status_code == 409
    assert again.json()["type"] == "/problems/idempotency-key-in-progress"


MUTATIONS = {
    ("patch", "/api/v1/users/me"),
    ("post", "/api/v1/workspaces"),
    ("patch", "/api/v1/workspaces/{workspace_id}"),
    ("delete", "/api/v1/workspaces/{workspace_id}"),
    ("post", "/api/v1/workspaces/{workspace_id}/invites"),
    ("delete", "/api/v1/workspaces/{workspace_id}/invites/{invite_id}"),
    ("delete", "/api/v1/workspaces/{workspace_id}/members/me"),
    ("delete", "/api/v1/workspaces/{workspace_id}/members/{user_id}"),
    ("put", "/api/v1/workspaces/{workspace_id}/owner"),
    ("post", "/api/v1/invites/accept"),
    ("post", "/api/v1/workspaces/{workspace_id}/ingredients"),
    ("patch", "/api/v1/workspaces/{workspace_id}/ingredients/{ingredient_id}"),
    ("delete", "/api/v1/workspaces/{workspace_id}/ingredients/{ingredient_id}"),
    ("post", "/api/v1/workspaces/{workspace_id}/images"),
    ("post", "/api/v1/workspaces/{workspace_id}/images/{image_id}/complete"),
    ("post", "/api/v1/workspaces/{workspace_id}/recipes"),
    ("patch", "/api/v1/workspaces/{workspace_id}/recipes/{recipe_id}"),
    ("delete", "/api/v1/workspaces/{workspace_id}/recipes/{recipe_id}"),
    ("post", "/api/v1/workspaces/{workspace_id}/tags"),
    ("patch", "/api/v1/workspaces/{workspace_id}/tags/{tag_id}"),
    ("delete", "/api/v1/workspaces/{workspace_id}/tags/{tag_id}"),
}


def test_exactly_the_mutations_accept_an_optional_key(app: FastAPI) -> None:
    found = {}
    for path, operations in app.openapi()["paths"].items():
        for method, operation in operations.items():
            for parameter in operation.get("parameters", []):
                if parameter["in"] == "header" and parameter["name"] == KEY:
                    found[(method, path)] = parameter["required"]

    assert set(found) == MUTATIONS
    assert set(found.values()) == {False}


def test_key_errors_join_the_endpoints_own_answers(app: FastAPI) -> None:
    paths = app.openapi()["paths"]
    create_invite = paths[f"{WORKSPACES}/{{workspace_id}}/invites"]["post"]["responses"]
    remove = paths[f"{WORKSPACES}/{{workspace_id}}/members/{{user_id}}"]["delete"]["responses"]

    assert "quota-exceeded" in create_invite["409"]["description"]
    assert "idempotency-key-in-progress" in create_invite["409"]["description"]
    assert "Workspace id or user id is not a UUID" in remove["422"]["description"]
    assert "idempotency-key-reused" in remove["422"]["description"]
    for method, path in MUTATIONS:
        responses = paths[path][method]["responses"]
        for code, text in IDEMPOTENCY_RESPONSES.items():
            assert text[1:] in responses[str(code)]["description"]


async def test_two_identical_requests_at_once_apply_one(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = {**await _signed_in(owner), KEY: "invite-race"}
    arrived: list[None] = []
    both_read = asyncio.Event()

    async def find_then_meet(*args: Any) -> StoredIdempotencyDTO | None:
        stored = await find(*args)
        arrived.append(None)
        if len(arrived) == 2:
            both_read.set()
        async with asyncio.timeout(5):
            await both_read.wait()
        return stored

    monkeypatch.setattr("app.api.idempotency.find", find_then_meet)

    responses = await asyncio.gather(
        *(client.post(f"{WORKSPACES}/{workspace_id}/invites", headers=headers) for _ in range(2))
    )

    done, refused = sorted(responses, key=lambda response: response.status_code)
    assert (done.status_code, refused.status_code) == (201, 409)
    assert refused.json()["type"] == "/problems/idempotency-key-in-progress"
    assert refused.headers["retry-after"] == "1"
    assert await _count(Invite, workspace_id=workspace_id) == 1
