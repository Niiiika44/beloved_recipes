import re
import uuid
from collections.abc import MutableMapping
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
from app.modules.identity.infrastructure.models import Invite, Membership, User, Workspace
from app.modules.identity.infrastructure.redis_session_store import RedisSessionStore
from app.modules.identity.routes.dependencies import get_session_store

API = "/api/v1"
WORKSPACES = f"{API}/workspaces"
ACCEPT = f"{API}/invites/accept"
ME = f"{API}/users/me"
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


def _sessions(client: Redis) -> RedisSessionStore:
    settings = get_settings().session
    return RedisSessionStore(
        client=client,
        idle_ttl_seconds=settings.idle_ttl_seconds,
        absolute_ttl_seconds=settings.absolute_ttl_seconds,
        operation_timeout_seconds=settings.operation_timeout_seconds,
        now=lambda: datetime.now(UTC),
    )


async def _signed_in(user: User) -> dict[str, str]:
    token = await _sessions(get_redis()).create(user.id, user.credentials_version)
    return {"Cookie": f"{get_settings().session.cookie_name}={token}"}


def _members_me(workspace_id: uuid.UUID | str) -> str:
    return f"{WORKSPACES}/{workspace_id}/members/me"


async def _leave(
    client: httpx.AsyncClient, workspace_id: uuid.UUID | str, headers: dict[str, str]
) -> httpx.Response:
    return await client.delete(_members_me(workspace_id), headers=headers)


async def _invite(
    client: httpx.AsyncClient, workspace_id: uuid.UUID, headers: dict[str, str]
) -> dict[str, Any]:
    response = await client.post(f"{WORKSPACES}/{workspace_id}/invites", headers=headers)
    assert response.status_code == 201
    body: dict[str, Any] = response.json()
    return body


async def _row(invite_id: str) -> Invite:
    async with get_session_factory()() as session:
        invite = await session.get(Invite, uuid.UUID(invite_id))
    assert invite is not None
    return invite


async def _role(user: User) -> tuple[uuid.UUID, WorkspaceRole] | None:
    async with get_session_factory()() as session:
        membership = await session.get(Membership, user.id)
    return None if membership is None else (membership.workspace_id, membership.role)


async def _execute(statement: str, **params: Any) -> None:
    async with get_session_factory()() as session:
        await session.execute(text(statement), params)
        await session.commit()


def _token(url: str) -> str:
    base = re.escape(get_settings().app.public_base_url)
    match = re.fullmatch(base + r"/invite#token=([A-Za-z0-9_-]{43})", url)
    assert match is not None, "link has an unexpected shape"
    return match.group(1)


def _without_request(body: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key not in {"request_id", "instance"}}


async def _remove(
    client: httpx.AsyncClient,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID | str,
    headers: dict[str, str],
) -> httpx.Response:
    return await client.delete(f"{WORKSPACES}/{workspace_id}/members/{user_id}", headers=headers)


def _owner_of(workspace_id: uuid.UUID) -> str:
    return f"{WORKSPACES}/{workspace_id}/owner"


async def _transfer(
    client: httpx.AsyncClient,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    headers: dict[str, str],
) -> httpx.Response:
    return await client.put(
        _owner_of(workspace_id), json={"user_id": str(user_id)}, headers=headers
    )


async def _roles(*users: User) -> list[tuple[uuid.UUID, WorkspaceRole] | None]:
    return [await _role(user) for user in users]


async def _delete(
    client: httpx.AsyncClient, workspace_id: uuid.UUID | str, headers: dict[str, str]
) -> httpx.Response:
    return await client.delete(f"{WORKSPACES}/{workspace_id}", headers=headers)


async def _contents(workspace_id: uuid.UUID) -> tuple[int | None, ...]:
    async with get_session_factory()() as session:
        return (
            await session.scalar(
                select(func.count()).select_from(Workspace).where(Workspace.id == workspace_id)
            ),
            await session.scalar(
                select(func.count())
                .select_from(Membership)
                .where(Membership.workspace_id == workspace_id)
            ),
            await session.scalar(
                select(func.count()).select_from(Invite).where(Invite.workspace_id == workspace_id)
            ),
        )


def _audit(records: list[MutableMapping[str, Any]]) -> list[MutableMapping[str, Any]]:
    return [record for record in records if record["event"].startswith("audit.")]


async def test_member_leaves_and_the_owner_stays(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)

    response = await _leave(client, workspace_id, await _signed_in(member))

    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert await _role(member) is None
    assert await _role(owner) == (workspace_id, WorkspaceRole.OWNER)


async def test_leaving_revokes_only_the_active_invites_of_the_leaver(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    member_headers = await _signed_in(member)
    active = await _invite(client, workspace_id, member_headers)
    used = await _invite(client, workspace_id, member_headers)
    expired = await _invite(client, workspace_id, member_headers)
    theirs = await _invite(client, workspace_id, await _signed_in(owner))
    await _execute(
        "UPDATE invites SET used_at = now(), used_by = :owner WHERE id = :id",
        owner=owner.id,
        id=uuid.UUID(used["id"]),
    )
    await _execute(
        "UPDATE invites SET expires_at = now() - interval '1 minute' WHERE id = :id",
        id=uuid.UUID(expired["id"]),
    )
    untouched = [used["id"], expired["id"], theirs["id"]]
    before = {invite_id: (await _row(invite_id)).updated_at for invite_id in untouched}

    await _leave(client, workspace_id, member_headers)

    assert (await _row(active["id"])).revoked_at is not None
    assert [(await _row(invite_id)).revoked_at for invite_id in untouched] == [None, None, None]
    assert {invite_id: (await _row(invite_id)).updated_at for invite_id in untouched} == before


async def test_link_of_the_leaver_no_longer_lets_anyone_in(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    member_headers = await _signed_in(member)
    link = await _invite(client, workspace_id, member_headers)
    await _leave(client, workspace_id, member_headers)

    response = await client.post(
        ACCEPT, json={"token": _token(link["url"])}, headers=await _signed_in(await _user("vera"))
    )

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/invite-revoked"


async def test_left_workspace_is_out_of_reach(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    headers = await _signed_in(member)
    await _leave(client, workspace_id, headers)

    read = await client.get(f"{WORKSPACES}/{workspace_id}", headers=headers)
    me = await client.get(ME, headers=headers)
    again = await _leave(client, workspace_id, headers)

    assert read.status_code == 404
    assert me.json()["workspace"] is None
    assert again.status_code == 404
    assert again.json()["type"] == "/problems/workspace-not-found"


async def test_after_leaving_one_may_create_a_workspace(client: httpx.AsyncClient) -> None:
    member = await _user("boris")
    workspace_id = await _workspace(await _user(), member)
    headers = await _signed_in(member)
    await _leave(client, workspace_id, headers)

    response = await client.post(WORKSPACES, json={"name": "Своя кухня"}, headers=headers)

    assert response.status_code == 201
    assert response.json()["role"] == "owner"


async def test_after_leaving_one_may_join_another_workspace(client: httpx.AsyncClient) -> None:
    member = await _user("boris")
    workspace_id = await _workspace(await _user(), member)
    other_owner = await _user("vera")
    other_workspace = await _workspace(other_owner)
    link = await _invite(client, other_workspace, await _signed_in(other_owner))
    headers = await _signed_in(member)
    await _leave(client, workspace_id, headers)

    response = await client.post(ACCEPT, json={"token": _token(link["url"])}, headers=headers)

    assert response.status_code == 200
    assert await _role(member) == (other_workspace, WorkspaceRole.MEMBER)


async def test_leaving_frees_a_seat_for_a_new_invite(client: httpx.AsyncClient) -> None:
    owner = await _user()
    members = [await _user(f"guest{index}") for index in range(9)]
    workspace_id = await _workspace(owner, *members)
    owner_headers = await _signed_in(owner)
    full = await client.post(f"{WORKSPACES}/{workspace_id}/invites", headers=owner_headers)
    await _leave(client, workspace_id, await _signed_in(members[0]))

    freed = await client.post(f"{WORKSPACES}/{workspace_id}/invites", headers=owner_headers)

    assert full.status_code == 409
    assert freed.status_code == 201


async def test_owner_cannot_leave(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner, await _user("boris"))
    headers = await _signed_in(owner)
    link = await _invite(client, workspace_id, headers)

    response = await _leave(client, workspace_id, headers)

    assert response.status_code == 409
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["type"] == "/problems/owner-cannot-leave"
    assert await _role(owner) == (workspace_id, WorkspaceRole.OWNER)
    assert (await _row(link["id"])).revoked_at is None


async def test_foreign_workspace_looks_like_a_missing_one(client: httpx.AsyncClient) -> None:
    stranger = await _user("vera")
    foreign = await _workspace(stranger, await _user("boris"))
    member = await _user()
    home = await _workspace(await _user("gleb"), member)
    headers = await _signed_in(member)

    to_foreign = await _leave(client, foreign, headers)
    to_missing = await _leave(client, uuid.uuid7(), headers)

    assert to_foreign.status_code == 404
    assert to_foreign.json()["type"] == "/problems/workspace-not-found"
    assert _without_request(to_foreign.json()) == _without_request(to_missing.json())
    assert await _role(member) == (home, WorkspaceRole.MEMBER)
    assert await _role(stranger) == (foreign, WorkspaceRole.OWNER)


async def test_malformed_workspace_id_is_422(client: httpx.AsyncClient) -> None:
    owner = await _user()
    await _workspace(owner)

    response = await _leave(client, "not-a-uuid", await _signed_in(owner))

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["errors"]] == [["path", "workspace_id"]]


async def test_anonymous_request_is_401(client: httpx.AsyncClient) -> None:
    member = await _user("boris")
    workspace_id = await _workspace(await _user(), member)

    response = await client.delete(_members_me(workspace_id))

    assert response.status_code == 401
    assert await _role(member) == (workspace_id, WorkspaceRole.MEMBER)


async def test_member_without_nickname_is_403(client: httpx.AsyncClient) -> None:
    nameless = await _user(nickname=None)
    workspace_id = await _workspace(await _user(), nameless)

    response = await _leave(client, workspace_id, await _signed_in(nameless))

    assert response.status_code == 403
    assert response.json()["type"] == "/problems/nickname-required"
    assert await _role(nameless) == (workspace_id, WorkspaceRole.MEMBER)


async def test_session_store_outage_is_503_and_nobody_leaves(
    app: FastAPI, client: httpx.AsyncClient, dead_redis: Redis
) -> None:
    member = await _user("boris")
    workspace_id = await _workspace(await _user(), member)
    headers = await _signed_in(member)
    app.dependency_overrides[get_session_store] = lambda: _sessions(dead_redis)

    response = await _leave(client, workspace_id, headers)

    assert response.status_code == 503
    assert await _role(member) == (workspace_id, WorkspaceRole.MEMBER)


async def test_departure_and_revoked_invites_are_audited_with_ids(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    headers = await _signed_in(member)
    link = await _invite(client, workspace_id, headers)

    with structlog.testing.capture_logs() as records:
        await _leave(client, workspace_id, headers)

    audit = [record for record in records if record["event"].startswith("audit.")]
    expected = {"workspace_id": str(workspace_id), "user_id": str(member.id), "log_level": "info"}
    assert audit == [
        {"event": "audit.member_left", **expected},
        {"event": "audit.invite_revoked", "invite_id": link["id"], **expected},
    ]
    assert [record for record in records if record["log_level"] == "error"] == []


async def test_refused_departure_is_not_audited(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)

    with structlog.testing.capture_logs() as records:
        await _leave(client, workspace_id, headers)

    assert [record for record in records if record["event"].startswith("audit.")] == []


def test_openapi_documents_leaving(app: FastAPI) -> None:
    operation = app.openapi()["paths"][f"{WORKSPACES}/{{workspace_id}}/members/me"]["delete"]

    assert operation["summary"]
    assert operation["tags"] == ["workspaces"]
    assert {"204", "401", "403", "404", "409", "422", "503"} <= set(operation["responses"])
    assert "requestBody" not in operation


async def test_owner_removes_a_member_and_the_others_stay(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    guest = await _user("chen")
    workspace_id = await _workspace(owner, member, guest)

    response = await _remove(client, workspace_id, member.id, await _signed_in(owner))

    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert await _roles(owner, member, guest) == [
        (workspace_id, WorkspaceRole.OWNER),
        None,
        (workspace_id, WorkspaceRole.MEMBER),
    ]


async def test_removed_member_loses_the_workspace(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    owner_headers = await _signed_in(owner)
    member_headers = await _signed_in(member)
    await _remove(client, workspace_id, member.id, owner_headers)

    read = await client.get(f"{WORKSPACES}/{workspace_id}", headers=member_headers)
    me = await client.get(ME, headers=member_headers)
    again = await _remove(client, workspace_id, member.id, owner_headers)

    assert read.status_code == 404
    assert me.json()["workspace"] is None
    assert again.status_code == 404
    assert again.json()["type"] == "/problems/member-not-found"


async def test_removal_revokes_only_the_invites_of_the_removed_member(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    owner_headers = await _signed_in(owner)
    theirs = await _invite(client, workspace_id, await _signed_in(member))
    mine = await _invite(client, workspace_id, owner_headers)

    await _remove(client, workspace_id, member.id, owner_headers)

    assert (await _row(theirs["id"])).revoked_at is not None
    assert (await _row(mine["id"])).revoked_at is None


async def test_removed_member_cannot_come_back_by_their_own_link(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    member_headers = await _signed_in(member)
    link = await _invite(client, workspace_id, member_headers)
    await _remove(client, workspace_id, member.id, await _signed_in(owner))

    response = await client.post(
        ACCEPT, json={"token": _token(link["url"])}, headers=member_headers
    )

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/invite-revoked"
    assert await _role(member) is None


async def test_removed_member_may_come_back_by_a_link_of_someone_who_stays(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    owner_headers = await _signed_in(owner)
    link = await _invite(client, workspace_id, owner_headers)
    await _remove(client, workspace_id, member.id, owner_headers)

    response = await client.post(
        ACCEPT, json={"token": _token(link["url"])}, headers=await _signed_in(member)
    )

    assert response.status_code == 200
    assert await _role(member) == (workspace_id, WorkspaceRole.MEMBER)


@pytest.mark.parametrize("target", ["guest", "owner"])
async def test_member_cannot_remove_anyone(client: httpx.AsyncClient, target: str) -> None:
    owner = await _user()
    member = await _user("boris")
    guest = await _user("chen")
    workspace_id = await _workspace(owner, member, guest)
    victim = {"guest": guest, "owner": owner}[target]
    before = await _roles(owner, member, guest)

    response = await _remove(client, workspace_id, victim.id, await _signed_in(member))

    assert response.status_code == 403
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["type"] == "/problems/workspace-owner-only"
    assert await _roles(owner, member, guest) == before


async def test_removing_a_non_member_looks_the_same_wherever_they_belong(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner, await _user("boris"))
    loner = await _user("vera")
    foreigner = await _user("gleb")
    elsewhere = await _workspace(foreigner)
    headers = await _signed_in(owner)

    to_loner = await _remove(client, workspace_id, loner.id, headers)
    to_foreigner = await _remove(client, workspace_id, foreigner.id, headers)

    assert to_foreigner.status_code == 404
    assert to_foreigner.json()["type"] == "/problems/member-not-found"
    assert _without_request(to_foreigner.json()) == _without_request(to_loner.json())
    assert await _role(foreigner) == (elsewhere, WorkspaceRole.OWNER)


async def test_outsider_cannot_remove_anyone_from_a_foreign_workspace(
    client: httpx.AsyncClient,
) -> None:
    member = await _user("boris")
    foreign = await _workspace(await _user("vera"), member)
    outsider = await _user()
    await _workspace(outsider)

    response = await _remove(client, foreign, member.id, await _signed_in(outsider))

    assert response.status_code == 404
    assert response.json()["type"] == "/problems/workspace-not-found"
    assert await _role(member) == (foreign, WorkspaceRole.MEMBER)


async def test_member_removing_themselves_leaves(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)

    response = await _remove(client, workspace_id, member.id, await _signed_in(member))

    assert response.status_code == 204
    assert await _roles(owner, member) == [(workspace_id, WorkspaceRole.OWNER), None]


async def test_owner_removing_themselves_is_refused_like_leaving(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner, await _user("boris"))

    response = await _remove(client, workspace_id, owner.id, await _signed_in(owner))

    assert response.status_code == 409
    assert response.json()["type"] == "/problems/owner-cannot-leave"
    assert await _role(owner) == (workspace_id, WorkspaceRole.OWNER)


async def test_removal_frees_a_seat_for_a_new_invite(client: httpx.AsyncClient) -> None:
    owner = await _user()
    members = [await _user(f"guest{index}") for index in range(9)]
    workspace_id = await _workspace(owner, *members)
    owner_headers = await _signed_in(owner)
    full = await client.post(f"{WORKSPACES}/{workspace_id}/invites", headers=owner_headers)
    await _remove(client, workspace_id, members[0].id, owner_headers)

    freed = await client.post(f"{WORKSPACES}/{workspace_id}/invites", headers=owner_headers)

    assert full.status_code == 409
    assert freed.status_code == 201


async def test_malformed_user_id_is_422(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)

    response = await _remove(client, workspace_id, "not-a-uuid", await _signed_in(owner))

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["errors"]] == [["path", "user_id"]]


async def test_removal_and_revoked_invites_are_audited_as_the_owners_acts(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    link = await _invite(client, workspace_id, await _signed_in(member))

    with structlog.testing.capture_logs() as records:
        await _remove(client, workspace_id, member.id, await _signed_in(owner))

    assert _audit(records) == [
        {
            "event": "audit.member_removed",
            "workspace_id": str(workspace_id),
            "actor_id": str(owner.id),
            "user_id": str(member.id),
            "log_level": "info",
        },
        {
            "event": "audit.invite_revoked",
            "workspace_id": str(workspace_id),
            "user_id": str(owner.id),
            "invite_id": link["id"],
            "log_level": "info",
        },
    ]


def test_openapi_documents_removal(app: FastAPI) -> None:
    operation = app.openapi()["paths"][f"{WORKSPACES}/{{workspace_id}}/members/{{user_id}}"][
        "delete"
    ]

    assert operation["summary"]
    assert operation["tags"] == ["workspaces"]
    assert {"204", "401", "403", "404", "409", "422", "503"} <= set(operation["responses"])
    assert "requestBody" not in operation


async def test_owner_hands_the_workspace_over(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    guest = await _user("chen")
    workspace_id = await _workspace(owner, member, guest)
    owner_headers = await _signed_in(owner)

    response = await _transfer(client, workspace_id, member.id, owner_headers)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["role"] == "member"
    assert (
        response.json()
        == (await client.get(f"{WORKSPACES}/{workspace_id}", headers=owner_headers)).json()
    )
    assert await _roles(owner, member, guest) == [
        (workspace_id, WorkspaceRole.MEMBER),
        (workspace_id, WorkspaceRole.OWNER),
        (workspace_id, WorkspaceRole.MEMBER),
    ]


async def test_repeating_the_transfer_is_refused_once_ownership_has_moved(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    owner_headers = await _signed_in(owner)
    await _transfer(client, workspace_id, member.id, owner_headers)

    again = await _transfer(client, workspace_id, member.id, owner_headers)

    assert again.status_code == 403
    assert again.json()["type"] == "/problems/workspace-owner-only"
    assert await _role(member) == (workspace_id, WorkspaceRole.OWNER)


async def test_transfer_to_oneself_changes_nothing_and_is_not_audited(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)

    with structlog.testing.capture_logs() as records:
        response = await _transfer(client, workspace_id, owner.id, await _signed_in(owner))

    assert response.status_code == 200
    assert response.json()["role"] == "owner"
    assert await _roles(owner, member) == [
        (workspace_id, WorkspaceRole.OWNER),
        (workspace_id, WorkspaceRole.MEMBER),
    ]
    assert _audit(records) == []


async def test_transfer_to_a_non_member_looks_the_same_wherever_they_belong(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner, await _user("boris"))
    loner = await _user("vera")
    foreigner = await _user("gleb")
    elsewhere = await _workspace(foreigner)
    headers = await _signed_in(owner)

    to_loner = await _transfer(client, workspace_id, loner.id, headers)
    to_foreigner = await _transfer(client, workspace_id, foreigner.id, headers)

    assert to_foreigner.status_code == 404
    assert to_foreigner.json()["type"] == "/problems/member-not-found"
    assert _without_request(to_foreigner.json()) == _without_request(to_loner.json())
    assert await _roles(owner, foreigner) == [
        (workspace_id, WorkspaceRole.OWNER),
        (elsewhere, WorkspaceRole.OWNER),
    ]


@pytest.mark.parametrize("target", ["guest", "member"])
async def test_member_cannot_transfer_ownership(client: httpx.AsyncClient, target: str) -> None:
    owner = await _user()
    member = await _user("boris")
    guest = await _user("chen")
    workspace_id = await _workspace(owner, member, guest)
    before = await _roles(owner, member, guest)

    response = await _transfer(
        client,
        workspace_id,
        {"guest": guest, "member": member}[target].id,
        await _signed_in(member),
    )

    assert response.status_code == 403
    assert response.json()["type"] == "/problems/workspace-owner-only"
    assert await _roles(owner, member, guest) == before


async def test_former_owner_may_leave_after_the_transfer(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    owner_headers = await _signed_in(owner)
    await _transfer(client, workspace_id, member.id, owner_headers)

    response = await _leave(client, workspace_id, owner_headers)

    assert response.status_code == 204
    assert await _roles(owner, member) == [None, (workspace_id, WorkspaceRole.OWNER)]


async def test_new_owner_may_remove_the_former_one(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    await _transfer(client, workspace_id, member.id, await _signed_in(owner))

    response = await _remove(client, workspace_id, owner.id, await _signed_in(member))

    assert response.status_code == 204
    assert await _roles(owner, member) == [None, (workspace_id, WorkspaceRole.OWNER)]


@pytest.mark.parametrize(
    ("body", "locations"),
    [
        ({"user_id": "not-a-uuid"}, [["body", "user_id"]]),
        ({}, [["body", "user_id"]]),
        ({"user_id": str(uuid.uuid7()), "role": "owner"}, [["body", "role"]]),
        (None, [["body"]]),
    ],
)
async def test_malformed_transfer_request_is_422(
    client: httpx.AsyncClient, body: dict[str, Any] | None, locations: list[list[str]]
) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner, await _user("boris"))

    response = await client.put(_owner_of(workspace_id), json=body, headers=await _signed_in(owner))

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["errors"]] == locations
    assert await _role(owner) == (workspace_id, WorkspaceRole.OWNER)


async def test_transfer_is_audited_from_the_old_owner_to_the_new_one(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)

    with structlog.testing.capture_logs() as records:
        await _transfer(client, workspace_id, member.id, await _signed_in(owner))

    assert _audit(records) == [
        {
            "event": "audit.ownership_transferred",
            "workspace_id": str(workspace_id),
            "from_user_id": str(owner.id),
            "to_user_id": str(member.id),
            "log_level": "info",
        }
    ]


def test_openapi_documents_the_transfer(app: FastAPI) -> None:
    spec = app.openapi()
    operation = spec["paths"][f"{WORKSPACES}/{{workspace_id}}/owner"]["put"]
    request = spec["components"]["schemas"]["TransferOwnershipRequest"]

    assert operation["summary"]
    assert operation["tags"] == ["workspaces"]
    assert {"200", "401", "403", "404", "422", "503"} <= set(operation["responses"])
    assert operation["requestBody"]["required"] is True
    assert operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/TransferOwnershipRequest"
    }
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/WorkspaceDetailResponse"
    }
    assert request["required"] == ["user_id"]
    assert request["properties"]["user_id"]["format"] == "uuid"
    assert request["additionalProperties"] is False


async def test_owner_deletes_the_workspace_for_everyone(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    guest = await _user("chen")
    workspace_id = await _workspace(owner, member, guest)
    headers = [await _signed_in(user) for user in (owner, member, guest)]

    response = await _delete(client, workspace_id, headers[0])

    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert [(await client.get(ME, headers=each)).json()["workspace"] for each in headers] == [
        None,
        None,
        None,
    ]
    assert [
        (await client.get(f"{WORKSPACES}/{workspace_id}", headers=each)).status_code
        for each in headers
    ] == [404, 404, 404]


async def test_deletion_removes_members_and_invites_of_this_workspace_only(
    client: httpx.AsyncClient,
) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    owner_headers = await _signed_in(owner)
    await _invite(client, workspace_id, owner_headers)
    await _invite(client, workspace_id, await _signed_in(member))
    neighbour_owner = await _user("gleb")
    neighbour = await _workspace(neighbour_owner, await _user("vera"))
    await _invite(client, neighbour, await _signed_in(neighbour_owner))

    await _delete(client, workspace_id, owner_headers)

    assert await _contents(workspace_id) == (0, 0, 0)
    assert await _contents(neighbour) == (1, 2, 1)


async def test_member_cannot_delete_the_workspace(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    await _invite(client, workspace_id, await _signed_in(owner))

    response = await _delete(client, workspace_id, await _signed_in(member))

    assert response.status_code == 403
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["type"] == "/problems/workspace-owner-only"
    assert await _contents(workspace_id) == (1, 2, 1)


async def test_former_owner_cannot_delete_after_the_transfer(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    owner_headers = await _signed_in(owner)
    await _transfer(client, workspace_id, member.id, owner_headers)

    response = await _delete(client, workspace_id, owner_headers)

    assert response.status_code == 403
    assert await _contents(workspace_id) == (1, 2, 0)


async def test_repeated_deletion_is_404(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner)
    headers = await _signed_in(owner)
    await _delete(client, workspace_id, headers)

    again = await _delete(client, workspace_id, headers)

    assert again.status_code == 404
    assert again.json()["type"] == "/problems/workspace-not-found"


async def test_after_deletion_everyone_may_start_again(client: httpx.AsyncClient) -> None:
    owner = await _user()
    member = await _user("boris")
    workspace_id = await _workspace(owner, member)
    owner_headers = await _signed_in(owner)
    other_owner = await _user("vera")
    other_workspace = await _workspace(other_owner)
    link = await _invite(client, other_workspace, await _signed_in(other_owner))
    await _delete(client, workspace_id, owner_headers)

    created = await client.post(
        WORKSPACES, json={"name": "Своя кухня"}, headers=await _signed_in(member)
    )
    joined = await client.post(ACCEPT, json={"token": _token(link["url"])}, headers=owner_headers)

    assert created.status_code == 201
    assert joined.status_code == 200
    assert await _role(owner) == (other_workspace, WorkspaceRole.MEMBER)


async def test_foreign_workspace_cannot_be_deleted_and_looks_missing(
    client: httpx.AsyncClient,
) -> None:
    foreign = await _workspace(await _user("vera"), await _user("boris"))
    outsider = await _user()
    await _workspace(outsider)
    headers = await _signed_in(outsider)

    to_foreign = await _delete(client, foreign, headers)
    to_missing = await _delete(client, uuid.uuid7(), headers)

    assert to_foreign.status_code == 404
    assert to_foreign.json()["type"] == "/problems/workspace-not-found"
    assert _without_request(to_foreign.json()) == _without_request(to_missing.json())
    assert await _contents(foreign) == (1, 2, 0)


async def test_malformed_workspace_id_is_422_on_deletion(client: httpx.AsyncClient) -> None:
    owner = await _user()
    await _workspace(owner)

    response = await _delete(client, "not-a-uuid", await _signed_in(owner))

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["errors"]] == [["path", "workspace_id"]]


async def test_deletion_is_audited_as_the_owners_act(client: httpx.AsyncClient) -> None:
    owner = await _user()
    workspace_id = await _workspace(owner, await _user("boris"))

    with structlog.testing.capture_logs() as records:
        await _delete(client, workspace_id, await _signed_in(owner))

    assert _audit(records) == [
        {
            "event": "audit.workspace_deleted",
            "workspace_id": str(workspace_id),
            "user_id": str(owner.id),
            "log_level": "info",
        }
    ]


def test_openapi_documents_deletion(app: FastAPI) -> None:
    operation = app.openapi()["paths"][f"{WORKSPACES}/{{workspace_id}}"]["delete"]

    assert operation["summary"]
    assert operation["tags"] == ["workspaces"]
    assert {"204", "401", "403", "404", "422", "503"} <= set(operation["responses"])
    assert "requestBody" not in operation
