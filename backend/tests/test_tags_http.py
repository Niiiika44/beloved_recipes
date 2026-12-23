import uuid
from typing import Any

import httpx
import pytest
from catalog_cook import Cook, new_cook
from fastapi import FastAPI
from sqlalchemy import func, select

from app.core.db import get_session_factory
from app.modules.catalog.infrastructure.models import Tag

TAGS = "/api/v1/workspaces/{workspace_id}/tags"


def _path(cook: Cook) -> str:
    return TAGS.format(workspace_id=cook.workspace_id)


async def _stored() -> int:
    async with get_session_factory()() as session:
        total = await session.scalar(select(func.count()).select_from(Tag))
    return total or 0


async def _tag(cook: Cook, name: str) -> Any:
    created = await cook.send("POST", _path(cook), {"name": name})
    assert created.status_code == 201
    return created.json()


@pytest.fixture
async def cook(client: httpx.AsyncClient) -> Cook:
    return await new_cook(client, "cook")


async def test_created_tag_is_answered_with_its_location(cook: Cook) -> None:
    created = await cook.send("POST", _path(cook), {"name": "  Завтрак "})

    assert created.status_code == 201
    assert created.json() == {"id": created.json()["id"], "name": "Завтрак"}
    assert created.headers["location"] == f"{_path(cook)}/{created.json()['id']}"


async def test_tags_are_listed_alphabetically_with_their_recipe_counts(cook: Cook) -> None:
    ids = {name: (await _tag(cook, name))["id"] for name in ["Иванушка", "Ёжик", "Иван-чай"]}
    recipes = _path(cook).removesuffix("/tags") + "/recipes"
    await cook.send("POST", recipes, {"title": "Рамен", "tag_ids": [ids["Ёжик"]]})

    listed = await cook.send("GET", _path(cook))

    assert listed.status_code == 200
    assert listed.json() == {
        "items": [
            {"id": ids["Ёжик"], "name": "Ёжик", "recipe_count": 1},
            {"id": ids["Иван-чай"], "name": "Иван-чай", "recipe_count": 0},
            {"id": ids["Иванушка"], "name": "Иванушка", "recipe_count": 0},
        ]
    }
    assert listed.headers["cache-control"] == "no-store"


async def test_taken_name_answers_with_the_existing_tag(cook: Cook) -> None:
    breakfast, lunch = await _tag(cook, "Завтрак"), await _tag(cook, "Обед")

    created = await cook.send("POST", _path(cook), {"name": "ЗАВТРАК"})
    renamed = await cook.send("PATCH", f"{_path(cook)}/{lunch['id']}", {"name": "завтрак"})

    for response in (created, renamed):
        assert response.status_code == 409
        assert response.json()["type"] == "/problems/tag-exists"
        assert response.json()["existing_id"] == breakfast["id"]
    assert await _stored() == 2


async def test_tag_can_be_renamed(cook: Cook) -> None:
    breakfast = await _tag(cook, "завтрак")

    renamed = await cook.send("PATCH", f"{_path(cook)}/{breakfast['id']}", {"name": "Завтрак"})

    assert renamed.status_code == 200
    assert renamed.json() == {"id": breakfast["id"], "name": "Завтрак"}
    items = (await cook.send("GET", _path(cook))).json()["items"]
    assert [item["name"] for item in items] == ["Завтрак"]


async def test_deleted_tag_is_not_found_again(cook: Cook) -> None:
    path = f"{_path(cook)}/{(await _tag(cook, 'Завтрак'))['id']}"

    deleted = await cook.send("DELETE", path)
    again = await cook.send("DELETE", path)

    assert (deleted.status_code, deleted.content) == (204, b"")
    assert again.status_code == 404
    assert again.json()["type"] == "/problems/tag-not-found"
    assert await _stored() == 0


async def test_tag_of_another_workspace_is_like_a_missing_one(client: httpx.AsyncClient) -> None:
    cook, stranger = await new_cook(client, "cook"), await new_cook(client, "stranger")
    theirs = await _tag(stranger, "Завтрак")

    for tag_id in (theirs["id"], uuid.uuid7()):
        for method, body in (("PATCH", {"name": "Мой"}), ("DELETE", None)):
            response = await cook.send(method, f"{_path(cook)}/{tag_id}", body)
            assert response.status_code == 404
            assert response.json()["type"] == "/problems/tag-not-found"

    outside = await cook.send("GET", _path(stranger))
    assert outside.status_code == 404
    assert outside.json()["type"] == "/problems/workspace-not-found"
    assert (await cook.send("GET", _path(cook))).json() == {"items": []}


@pytest.mark.parametrize(
    ("name", "reason"), [(" ", "empty"), ("я" * 51, "too_long"), ("а\u200b", "bad_characters")]
)
async def test_bad_name_points_at_the_name(cook: Cook, name: str, reason: str) -> None:
    breakfast = await _tag(cook, "Завтрак")

    created = await cook.send("POST", _path(cook), {"name": name})
    renamed = await cook.send("PATCH", f"{_path(cook)}/{breakfast['id']}", {"name": name})

    for response in (created, renamed):
        assert response.status_code == 422
        assert response.json()["type"] == "/problems/tag-name-invalid"
        assert response.json()["errors"][0]["loc"] == ["body", "name"]
        assert response.json()["errors"][0]["type"] == reason


async def test_body_must_be_json_with_a_name_only(cook: Cook) -> None:
    breakfast = await _tag(cook, "Завтрак")
    one = f"{_path(cook)}/{breakfast['id']}"
    headers = {**cook.headers, "Content-Type": "text/plain"}

    responses = [
        await cook.client.post(_path(cook), content='{"name": "Обед"}', headers=headers),
        await cook.send("POST", _path(cook), {"name": "Обед", "color": "red"}),
        await cook.send("PATCH", one, {"name": "Обед", "color": "red"}),
        await cook.send("PATCH", one, {}),
    ]

    assert [response.status_code for response in responses] == [422] * 4
    assert await _stored() == 1


async def test_tags_need_a_session_and_a_nickname(client: httpx.AsyncClient) -> None:
    newcomer = await new_cook(client, None)

    anonymous = await client.post(_path(newcomer), json={"name": "Завтрак"})
    unnamed = await newcomer.send("POST", _path(newcomer), {"name": "Завтрак"})

    assert (anonymous.status_code, unnamed.status_code) == (401, 403)
    assert await _stored() == 0


async def test_repeated_changes_with_one_key_are_answered_as_the_first(cook: Cook) -> None:
    created = [
        await cook.send("POST", _path(cook), {"name": "Завтрак"}, key="tag-1") for _ in range(2)
    ]
    path = created[0].headers["location"]
    renamed = [await cook.send("PATCH", path, {"name": "Обед"}, key="tag-2") for _ in range(2)]
    deleted = [await cook.send("DELETE", path, key="tag-3") for _ in range(2)]

    assert [response.status_code for response in created] == [201, 201]
    assert [response.status_code for response in renamed] == [200, 200]
    assert [response.status_code for response in deleted] == [204, 204]
    for first, again in (created, renamed, deleted):
        assert again.content == first.content
        assert again.headers["idempotent-replayed"] == "true"


def test_tags_are_described_in_openapi(app: FastAPI) -> None:
    paths = app.openapi()["paths"]
    many = paths["/api/v1/workspaces/{workspace_id}/tags"]
    one = paths["/api/v1/workspaces/{workspace_id}/tags/{tag_id}"]

    assert [many["post"]["summary"], many["get"]["summary"]] == [
        "Add a tag to a workspace",
        "List tags of a workspace",
    ]
    assert [one["patch"]["summary"], one["delete"]["summary"]] == [
        "Rename a tag of a workspace",
        "Delete a tag of a workspace",
    ]
    assert "tag-exists" in many["post"]["responses"]["409"]["description"]
    assert "quota-exceeded" in many["post"]["responses"]["409"]["description"]
    assert "tag-exists" in one["patch"]["responses"]["409"]["description"]
    assert "Location" in many["post"]["responses"]["201"]["description"]
    for method in ("patch", "delete"):
        assert "tag-not-found" in one[method]["responses"]["404"]["description"]
