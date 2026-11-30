import asyncio
import json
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
from app.modules.identity.infrastructure.models import Membership, User, Workspace
from app.modules.identity.infrastructure.redis_rate_limiter import RedisRateLimiter
from app.modules.identity.infrastructure.redis_session_store import RedisSessionStore
from app.modules.identity.routes.dependencies import get_rate_limiter

WORKSPACES = "/api/v1/workspaces"
ME = "/api/v1/users/me"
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


def _sessions() -> RedisSessionStore:
    settings = get_settings().session
    return RedisSessionStore(
        client=get_redis(),
        idle_ttl_seconds=settings.idle_ttl_seconds,
        absolute_ttl_seconds=settings.absolute_ttl_seconds,
        operation_timeout_seconds=settings.operation_timeout_seconds,
        now=lambda: datetime.now(UTC),
    )


async def _signed_in(user: User) -> dict[str, str]:
    token = await _sessions().create(user.id, user.credentials_version)
    return {"Cookie": f"{get_settings().session.cookie_name}={token}"}


async def _create(
    client: httpx.AsyncClient, headers: dict[str, str], body: Any = None
) -> httpx.Response:
    return await client.post(
        WORKSPACES, headers=headers, json={"name": "Дом"} if body is None else body
    )


async def _count(model: type[Any]) -> int:
    async with get_session_factory()() as session:
        found = await session.scalar(select(func.count()).select_from(model))
    return int(found or 0)


async def _leave(user: User) -> None:
    async with get_session_factory()() as session:
        await session.execute(text("DELETE FROM memberships WHERE user_id = :id"), {"id": user.id})
        await session.commit()


async def _limit_counter(user: User) -> str | None:
    value = await get_redis().get(f"rate_limit:workspace_create:{user.id}")
    return None if value is None else str(value)


async def test_creates_workspace_with_its_creator_as_owner(client: httpx.AsyncClient) -> None:
    user = await _user()

    response = await _create(client, await _signed_in(user), {"name": "  Дом  "})

    body = response.json()
    assert response.status_code == 201
    assert set(body) == {"id", "name", "theme", "role", "created_at"}
    assert body["name"] == "Дом"
    assert body["theme"] == "light"
    assert body["role"] == "owner"
    assert response.headers["location"] == f"{WORKSPACES}/{body['id']}"
    assert response.headers["cache-control"] == "no-store"
    async with get_session_factory()() as session:
        stored = await session.get(Workspace, uuid.UUID(body["id"]))
        membership = await session.get(Membership, user.id)
    assert stored is not None
    assert stored.name == "Дом"
    assert datetime.fromisoformat(body["created_at"]) == stored.created_at
    assert membership is not None
    assert membership.workspace_id == stored.id
    assert membership.role == WorkspaceRole.OWNER


async def test_created_workspace_shows_in_the_profile(client: httpx.AsyncClient) -> None:
    user = await _user()
    headers = await _signed_in(user)
    created = (await _create(client, headers)).json()

    response = await client.get(ME, headers=headers)

    assert response.json()["workspace"] == {"id": created["id"], "name": "Дом", "role": "owner"}


@pytest.mark.parametrize("theme", ["dark", "light", "pink"])
async def test_theme_is_taken_from_the_request(client: httpx.AsyncClient, theme: str) -> None:
    user = await _user()

    response = await _create(client, await _signed_in(user), {"name": "Дом", "theme": theme})

    assert response.status_code == 201
    assert response.json()["theme"] == theme
    async with get_session_factory()() as session:
        stored = await session.scalar(select(Workspace.theme))
    assert stored == theme


async def test_name_with_zwj_emoji_is_accepted(client: httpx.AsyncClient) -> None:
    user = await _user()
    name = "Кухня \U0001f468‍\U0001f469‍\U0001f467"

    response = await _create(client, await _signed_in(user), {"name": name})

    assert response.status_code == 201
    assert response.json()["name"] == name


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("", "empty"),
        ("   ", "empty"),
        ("я" * 101, "too_long"),
        ("moc‮.live", "bad_characters"),
        ("Дом\nкухня", "bad_characters"),
    ],
    ids=["empty", "spaces_only", "too_long", "rlo", "newline"],
)
async def test_invalid_name_is_422_with_reason(
    client: httpx.AsyncClient, name: str, reason: str
) -> None:
    user = await _user()

    response = await _create(client, await _signed_in(user), {"name": name})

    body = response.json()
    assert response.status_code == 422
    assert response.headers["content-type"] == PROBLEM_JSON
    assert body["type"] == "/problems/workspace-name-invalid"
    assert [(error["loc"], error["type"]) for error in body["errors"]] == [
        (["body", "name"], reason)
    ]
    assert await _count(Workspace) == 0
    assert await _limit_counter(user) is None


@pytest.mark.parametrize(
    "body",
    [
        {"name": None},
        {},
        {"name": "Дом", "theme": "neon"},
        {"name": "Дом", "theme": None},
        {"name": "Дом", "owner_id": str(uuid.uuid4())},
        ["Дом"],
    ],
    ids=["null_name", "missing_name", "unknown_theme", "null_theme", "unknown_field", "array"],
)
async def test_malformed_body_is_422(client: httpx.AsyncClient, body: Any) -> None:
    user = await _user()

    response = await _create(client, await _signed_in(user), body)

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/validation-error"
    assert await _count(Workspace) == 0


async def test_non_json_body_is_rejected(client: httpx.AsyncClient) -> None:
    user = await _user()
    headers = await _signed_in(user)

    response = await client.post(
        WORKSPACES,
        headers={**headers, "Content-Type": "text/plain"},
        content=json.dumps({"name": "Дом"}),
    )

    assert response.status_code == 422
    assert await _count(Workspace) == 0


async def test_member_cannot_create_another_workspace(client: httpx.AsyncClient) -> None:
    user = await _user()
    headers = await _signed_in(user)
    await _create(client, headers)

    response = await _create(client, headers, {"name": "Второй"})

    assert response.status_code == 409
    assert response.json()["type"] == "/problems/already-in-workspace"
    assert await _count(Workspace) == 1
    assert await _limit_counter(user) == "1"


async def test_fourth_creation_in_a_day_is_rate_limited(client: httpx.AsyncClient) -> None:
    user = await _user()
    headers = await _signed_in(user)
    for _ in range(3):
        assert (await _create(client, headers)).status_code == 201
        await _leave(user)

    with structlog.testing.capture_logs() as records:
        response = await _create(client, headers)

    assert response.status_code == 429
    assert response.json()["type"] == "/problems/rate-limited"
    assert 0 < int(response.headers["retry-after"]) <= 86400
    assert await _count(Workspace) == 3
    assert await _count(Membership) == 0
    assert {
        "event": "security.rate_limited",
        "action": "workspace_create",
        "scope": "user",
        "log_level": "warning",
    } in records


async def test_limit_is_counted_per_user(client: httpx.AsyncClient) -> None:
    first = await _user()
    second = await _user("boris")
    for _ in range(3):
        await _create(client, await _signed_in(first))
        await _leave(first)

    response = await _create(client, await _signed_in(second))

    assert response.status_code == 201


async def test_parallel_creations_up_to_the_limit_make_one_workspace(
    client: httpx.AsyncClient,
) -> None:
    user = await _user()
    headers = await _signed_in(user)

    responses = await asyncio.gather(*(_create(client, headers) for _ in range(3)))

    assert sorted(response.status_code for response in responses) == [201, 409, 409]
    assert await _count(Workspace) == 1
    assert await _count(Membership) == 1
    assert await _limit_counter(user) == "1"


async def test_burst_of_parallel_creations_spends_one_attempt(client: httpx.AsyncClient) -> None:
    user = await _user()
    headers = await _signed_in(user)

    responses = await asyncio.gather(*(_create(client, headers) for _ in range(10)))

    assert Counter(response.status_code for response in responses) == {201: 1, 409: 9}
    assert await _count(Workspace) == 1
    assert await _count(Membership) == 1
    assert await _limit_counter(user) == "1"


async def test_user_without_nickname_is_403(client: httpx.AsyncClient) -> None:
    user = await _user(nickname=None)

    response = await _create(client, await _signed_in(user))

    assert response.status_code == 403
    assert response.json()["type"] == "/problems/nickname-required"
    assert await _count(Workspace) == 0


async def test_anonymous_request_is_401(client: httpx.AsyncClient) -> None:
    response = await _create(client, {})

    assert response.status_code == 401
    assert await _count(Workspace) == 0


async def test_rate_limiter_outage_is_503_and_creates_nothing(
    app: FastAPI, client: httpx.AsyncClient, dead_redis: Redis
) -> None:
    user = await _user()
    headers = await _signed_in(user)
    app.dependency_overrides[get_rate_limiter] = lambda: RedisRateLimiter(
        client=dead_redis, operation_timeout_seconds=0.2
    )

    response = await _create(client, headers)

    assert response.status_code == 503
    assert await _count(Workspace) == 0


async def test_audit_names_workspace_and_user_but_not_the_name(
    client: httpx.AsyncClient,
) -> None:
    user = await _user()
    headers = await _signed_in(user)

    with structlog.testing.capture_logs() as records:
        response = await _create(client, headers, {"name": "Тайная кухня"})

    created = response.json()
    assert {
        "event": "audit.workspace_created",
        "workspace_id": created["id"],
        "user_id": str(user.id),
        "log_level": "info",
    } in records
    assert "Тайная кухня" not in repr(records)


async def test_refused_creation_is_not_audited(client: httpx.AsyncClient) -> None:
    user = await _user()
    headers = await _signed_in(user)
    await _create(client, headers)

    with structlog.testing.capture_logs() as records:
        await _create(client, headers)

    assert [record for record in records if record["event"].startswith("audit.")] == []


def test_openapi_documents_workspace_creation(app: FastAPI) -> None:
    operation = app.openapi()["paths"][WORKSPACES]["post"]

    assert operation["summary"]
    assert operation["tags"] == ["workspaces"]
    assert {"201", "401", "403", "409", "422", "429", "503"} <= set(operation["responses"])


def _without_request(body: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key not in {"request_id", "instance"}}


async def _member_of(workspace_id: str, user: User, joined_at: datetime | None = None) -> None:
    async with get_session_factory()() as session:
        session.add(
            Membership(
                user_id=user.id,
                workspace_id=uuid.UUID(workspace_id),
                role=WorkspaceRole.MEMBER,
                joined_at=joined_at or datetime.now(UTC),
            )
        )
        await session.commit()


async def _own_workspace(client: httpx.AsyncClient, user: User, **body: Any) -> dict[str, Any]:
    response = await _create(client, await _signed_in(user), {"name": "Дом", **body})
    assert response.status_code == 201
    created: dict[str, Any] = response.json()
    return created


async def test_owner_reads_their_workspace(client: httpx.AsyncClient) -> None:
    owner = await _user()
    created = await _own_workspace(client, owner, theme="pink")

    response = await client.get(f"{WORKSPACES}/{created['id']}", headers=await _signed_in(owner))

    assert response.status_code == 200
    assert response.json() == created
    assert response.headers["cache-control"] == "no-store"


async def test_location_of_a_new_workspace_leads_to_it(client: httpx.AsyncClient) -> None:
    owner = await _user()
    headers = await _signed_in(owner)
    created = await _create(client, headers)

    response = await client.get(created.headers["location"], headers=headers)

    assert response.status_code == 200
    assert response.json() == created.json()


async def test_member_reads_the_workspace_with_their_own_role(client: httpx.AsyncClient) -> None:
    created = await _own_workspace(client, await _user())
    member = await _user("boris")
    await _member_of(created["id"], member)

    response = await client.get(f"{WORKSPACES}/{created['id']}", headers=await _signed_in(member))

    assert response.status_code == 200
    assert response.json()["role"] == "member"
    assert response.json()["id"] == created["id"]


@pytest.mark.parametrize("suffix", ["", "/members"], ids=["workspace", "members"])
async def test_foreign_workspace_looks_like_a_missing_one(
    client: httpx.AsyncClient, suffix: str
) -> None:
    foreign = await _own_workspace(client, await _user())
    outsider = await _user("boris")
    await _own_workspace(client, outsider)
    headers = await _signed_in(outsider)

    to_foreign = await client.get(f"{WORKSPACES}/{foreign['id']}{suffix}", headers=headers)
    to_missing = await client.get(f"{WORKSPACES}/{uuid.uuid7()}{suffix}", headers=headers)

    assert to_foreign.status_code == 404
    assert to_missing.status_code == 404
    assert to_foreign.json()["type"] == "/problems/workspace-not-found"
    assert _without_request(to_foreign.json()) == _without_request(to_missing.json())
    assert set(to_foreign.headers) == set(to_missing.headers)


async def test_user_without_workspace_gets_not_found(client: httpx.AsyncClient) -> None:
    foreign = await _own_workspace(client, await _user())

    response = await client.get(
        f"{WORKSPACES}/{foreign['id']}", headers=await _signed_in(await _user("boris"))
    )

    assert response.status_code == 404


@pytest.mark.parametrize("suffix", ["", "/members"], ids=["workspace", "members"])
async def test_malformed_workspace_id_is_422(client: httpx.AsyncClient, suffix: str) -> None:
    headers = await _signed_in(await _user())

    response = await client.get(f"{WORKSPACES}/not-a-uuid{suffix}", headers=headers)

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/validation-error"
    assert [error["loc"] for error in response.json()["errors"]] == [["path", "workspace_id"]]


async def test_malformed_workspace_id_without_session_is_401(client: httpx.AsyncClient) -> None:
    response = await client.get(f"{WORKSPACES}/not-a-uuid")

    assert response.status_code == 401


async def test_reading_without_session_is_401(client: httpx.AsyncClient) -> None:
    created = await _own_workspace(client, await _user())

    response = await client.get(f"{WORKSPACES}/{created['id']}")

    assert response.status_code == 401


async def test_member_without_nickname_is_403(client: httpx.AsyncClient) -> None:
    created = await _own_workspace(client, await _user())
    nameless = await _user(nickname=None)
    await _member_of(created["id"], nameless)

    response = await client.get(f"{WORKSPACES}/{created['id']}", headers=await _signed_in(nameless))

    assert response.status_code == 403
    assert response.json()["type"] == "/problems/nickname-required"


async def test_members_are_listed_in_join_order_without_email(client: httpx.AsyncClient) -> None:
    owner = await _user()
    created = await _own_workspace(client, owner)
    member = await _user("boris")
    await _member_of(created["id"], member, joined_at=datetime.now(UTC) + timedelta(minutes=5))

    response = await client.get(
        f"{WORKSPACES}/{created['id']}/members", headers=await _signed_in(member)
    )

    body = response.json()
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert set(body) == {"items"}
    assert [item["user_id"] for item in body["items"]] == [str(owner.id), str(member.id)]
    assert [item["role"] for item in body["items"]] == ["owner", "member"]
    for item in body["items"]:
        assert set(item) == {
            "user_id",
            "nickname",
            "display_name",
            "avatar_url",
            "role",
            "joined_at",
        }
    assert body["items"][0]["nickname"] == owner.nickname
    assert body["items"][0]["display_name"] == owner.display_name
    assert owner.email not in response.text
    assert member.email not in response.text


async def test_access_log_names_the_workspace(client: httpx.AsyncClient) -> None:
    owner = await _user()
    created = await _own_workspace(client, owner)
    headers = await _signed_in(owner)

    with structlog.testing.capture_logs() as records:
        await client.get(f"{WORKSPACES}/{created['id']}/members", headers=headers)

    [access] = [record for record in records if record["event"] == "http.requested"]
    assert access["workspace_id"] == created["id"]
    assert access["user_id"] == str(owner.id)


async def test_access_log_without_workspace_access_has_no_workspace(
    client: httpx.AsyncClient,
) -> None:
    headers = await _signed_in(await _user())

    with structlog.testing.capture_logs() as records:
        await client.get(f"{WORKSPACES}/{uuid.uuid7()}", headers=headers)

    [access] = [record for record in records if record["event"] == "http.requested"]
    assert access["workspace_id"] is None


@pytest.mark.parametrize("suffix", ["", "/members"], ids=["workspace", "members"])
def test_openapi_documents_workspace_reading(app: FastAPI, suffix: str) -> None:
    operation = app.openapi()["paths"][f"{WORKSPACES}/{{workspace_id}}{suffix}"]["get"]

    assert operation["summary"]
    assert operation["tags"] == ["workspaces"]
    assert {"200", "401", "403", "404", "422"} <= set(operation["responses"])
    [parameter] = operation["parameters"]
    assert parameter["name"] == "workspace_id"
    assert parameter["in"] == "path"
    assert parameter["schema"]["format"] == "uuid"


async def _patch(
    client: httpx.AsyncClient, workspace_id: str, user: User, body: Any, **headers: str
) -> httpx.Response:
    return await client.patch(
        f"{WORKSPACES}/{workspace_id}",
        headers={**(await _signed_in(user)), **headers},
        content=json.dumps(body),
    )


async def test_owner_renames_the_workspace(client: httpx.AsyncClient) -> None:
    owner = await _user()
    created = await _own_workspace(client, owner)

    response = await _patch(
        client, created["id"], owner, {"name": "  Кухня  "}, **{"Content-Type": "application/json"}
    )

    assert response.status_code == 200
    assert response.json() == {**created, "name": "Кухня"}
    assert response.headers["cache-control"] == "no-store"
    me = await client.get(ME, headers=await _signed_in(owner))
    assert me.json()["workspace"]["name"] == "Кухня"


async def test_member_changes_the_theme_for_everyone(client: httpx.AsyncClient) -> None:
    owner = await _user()
    created = await _own_workspace(client, owner)
    member = await _user("boris")
    await _member_of(created["id"], member)

    response = await _patch(
        client,
        created["id"],
        member,
        {"theme": "pink"},
        **{"Content-Type": "application/merge-patch+json"},
    )

    assert response.status_code == 200
    assert response.json()["role"] == "member"
    seen_by_owner = await client.get(
        f"{WORKSPACES}/{created['id']}", headers=await _signed_in(owner)
    )
    assert seen_by_owner.json()["theme"] == "pink"


@pytest.mark.parametrize("body", [{}, {"name": "Дом"}, {"name": " Дом ", "theme": "light"}])
async def test_unchanged_workspace_is_not_audited(client: httpx.AsyncClient, body: Any) -> None:
    owner = await _user()
    created = await _own_workspace(client, owner)

    with structlog.testing.capture_logs() as records:
        response = await _patch(
            client, created["id"], owner, body, **{"Content-Type": "application/json"}
        )

    assert response.status_code == 200
    assert response.json() == created
    assert [record for record in records if record["event"].startswith("audit.")] == []


async def test_update_is_audited_with_field_names_only(client: httpx.AsyncClient) -> None:
    owner = await _user()
    created = await _own_workspace(client, owner)

    with structlog.testing.capture_logs() as records:
        await _patch(
            client,
            created["id"],
            owner,
            {"name": "Тайная кухня"},
            **{"Content-Type": "application/json"},
        )

    assert {
        "event": "audit.workspace_updated",
        "workspace_id": created["id"],
        "user_id": str(owner.id),
        "fields_updated": ["name"],
        "log_level": "info",
    } in records
    assert "Тайная кухня" not in repr(records)


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ({"name": None}, "validation-error"),
        ({"theme": None}, "validation-error"),
        ({"theme": "neon"}, "validation-error"),
        ({"name": "Дом", "owner_id": "x"}, "validation-error"),
        ({"name": "   "}, "workspace-name-invalid"),
        ({"name": "я" * 101}, "workspace-name-invalid"),
    ],
    ids=["null_name", "null_theme", "unknown_theme", "unknown_field", "blank_name", "long_name"],
)
async def test_invalid_patch_is_422_and_changes_nothing(
    client: httpx.AsyncClient, body: Any, problem: str
) -> None:
    owner = await _user()
    created = await _own_workspace(client, owner)

    response = await _patch(
        client, created["id"], owner, body, **{"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["type"] == f"/problems/{problem}"
    after = await client.get(f"{WORKSPACES}/{created['id']}", headers=await _signed_in(owner))
    assert after.json() == created


async def test_non_json_patch_is_rejected(client: httpx.AsyncClient) -> None:
    owner = await _user()
    created = await _own_workspace(client, owner)

    response = await _patch(
        client, created["id"], owner, {"name": "Кухня"}, **{"Content-Type": "text/plain"}
    )

    assert response.status_code == 422


async def test_foreign_workspace_cannot_be_patched(client: httpx.AsyncClient) -> None:
    foreign = await _own_workspace(client, await _user())

    response = await _patch(
        client,
        foreign["id"],
        await _user("boris"),
        {"name": "Чужое"},
        **{"Content-Type": "application/json"},
    )

    assert response.status_code == 404
    assert response.json()["type"] == "/problems/workspace-not-found"


async def test_parallel_edits_of_different_fields_both_survive(client: httpx.AsyncClient) -> None:
    owner = await _user()
    created = await _own_workspace(client, owner)
    member = await _user("boris")
    await _member_of(created["id"], member)
    json_type = {"Content-Type": "application/json"}

    responses = await asyncio.gather(
        _patch(client, created["id"], owner, {"name": "Кухня"}, **json_type),
        _patch(client, created["id"], member, {"theme": "pink"}, **json_type),
    )

    assert [response.status_code for response in responses] == [200, 200]
    final = await client.get(f"{WORKSPACES}/{created['id']}", headers=await _signed_in(owner))
    assert (final.json()["name"], final.json()["theme"]) == ("Кухня", "pink")


def test_openapi_documents_workspace_editing(app: FastAPI) -> None:
    operation = app.openapi()["paths"][f"{WORKSPACES}/{{workspace_id}}"]["patch"]

    assert operation["summary"]
    assert operation["tags"] == ["workspaces"]
    assert {"200", "401", "403", "404", "422"} <= set(operation["responses"])
