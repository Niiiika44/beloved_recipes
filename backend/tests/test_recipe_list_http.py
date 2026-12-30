import json
import uuid
from base64 import urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from catalog_cook import Cook, new_cook
from fastapi import FastAPI
from sqlalchemy import select

from app.core.db import get_session_factory
from app.modules.catalog.infrastructure.models import Ingredient, Recipe

START = datetime(2026, 12, 24, 12, tzinfo=UTC)
SORTS = ["newest", "title", "active_time"]


def _path(cook: Cook) -> str:
    return f"/api/v1/workspaces/{cook.workspace_id}/recipes"


async def _fill(cook: Cook, count: int) -> list[str]:
    recipes = [
        Recipe(
            id=uuid.uuid4(),
            workspace_id=cook.workspace_id,
            title=f"Рецепт {number:02}",
            search_title=f" рецепт {number:02}",
            instructions="",
            active_time_minutes=None if number % 3 == 0 else number,
            created_at=START - timedelta(minutes=number),
        )
        for number in range(count)
    ]
    ids = [str(recipe.id) for recipe in recipes]
    async with get_session_factory()() as session:
        session.add_all(recipes)
        await session.commit()
    return ids


async def _get(cook: Cook, **params: Any) -> httpx.Response:
    return await cook.client.get(_path(cook), params=params, headers=cook.headers)


def _raw(content: dict[str, Any]) -> str:
    return urlsafe_b64encode(json.dumps(content).encode()).rstrip(b"=").decode()


@pytest.fixture
async def cook(client: httpx.AsyncClient) -> Cook:
    return await new_cook(client, "cook")


async def test_catalog_opens_with_the_twenty_newest_and_goes_on_to_the_end(cook: Cook) -> None:
    ids = await _fill(cook, 45)

    first = await _get(cook)
    second = await _get(cook, cursor=first.json()["next_cursor"])
    third = await _get(cook, cursor=second.json()["next_cursor"])

    pages = [response.json()["items"] for response in (first, second, third)]
    assert [len(page) for page in pages] == [20, 20, 5]
    assert [item["id"] for page in pages for item in page] == ids
    assert third.json()["next_cursor"] is None
    assert first.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("sort", SORTS)
async def test_every_sort_lists_each_recipe_once(cook: Cook, sort: str) -> None:
    ids = await _fill(cook, 11)
    seen: list[str] = []
    params: dict[str, Any] = {"sort": sort, "limit": 2}

    for _ in range(6):
        response = await _get(cook, **params)
        assert response.status_code == 200
        seen += [item["id"] for item in response.json()["items"]]
        params["cursor"] = response.json()["next_cursor"]

    assert params["cursor"] is None
    assert sorted(seen) == sorted(ids)


async def test_card_has_only_what_the_list_shows(cook: Cook) -> None:
    tag = await cook.send(
        "POST", f"/api/v1/workspaces/{cook.workspace_id}/tags", {"name": "Завтрак"}
    )
    tag_id = tag.json()["id"]
    created = await cook.send(
        "POST",
        _path(cook),
        {
            "title": "Омлет",
            "instructions": "Взбить",
            "active_time_minutes": 10,
            "tag_ids": [tag_id],
        },
    )

    response = await _get(cook)

    assert response.json() == {
        "items": [
            {
                "id": created.json()["id"],
                "title": "Омлет",
                "active_time_minutes": 10,
                "tag_ids": [tag_id],
                "image": None,
            }
        ],
        "next_cursor": None,
    }


async def test_exactly_one_full_page_has_no_next_one(cook: Cook) -> None:
    await _fill(cook, 20)

    response = await _get(cook)

    assert len(response.json()["items"]) == 20
    assert response.json()["next_cursor"] is None


async def test_empty_catalog_is_an_empty_page(cook: Cook) -> None:
    response = await _get(cook)

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}


async def test_recipe_added_meanwhile_does_not_shift_the_next_page(cook: Cook) -> None:
    ids = await _fill(cook, 4)
    first = await _get(cook, limit=2)

    await cook.send("POST", _path(cook), {"title": "Только что"})
    second = await _get(cook, limit=2, cursor=first.json()["next_cursor"])

    assert [item["id"] for item in second.json()["items"]] == ids[2:]


async def test_page_after_the_longest_title_opens(cook: Cook) -> None:
    for title in ("🍲" * 200, "Яблоко"):
        created = await cook.send("POST", _path(cook), {"title": title})
        assert created.status_code == 201

    first = await _get(cook, sort="title", limit=1)
    second = await _get(cook, sort="title", limit=1, cursor=first.json()["next_cursor"])

    assert first.json()["items"][0]["title"] == "🍲" * 200
    assert second.status_code == 200
    assert second.json()["items"][0]["title"] == "Яблоко"


async def test_list_of_another_workspace_is_not_found(client: httpx.AsyncClient) -> None:
    cook = await new_cook(client, "cook")
    stranger = await new_cook(client, "stranger")
    await _fill(stranger, 3)

    foreign = await client.get(_path(stranger), headers=cook.headers)
    own = await _get(cook)

    assert foreign.status_code == 404
    assert foreign.json()["type"] == "/problems/workspace-not-found"
    assert own.json()["items"] == []


async def test_cursor_of_a_neighbour_shows_none_of_their_recipes(
    client: httpx.AsyncClient,
) -> None:
    cook = await new_cook(client, "cook")
    stranger = await new_cook(client, "stranger")
    ids = await _fill(cook, 3)
    await _fill(stranger, 3)
    theirs = (await _get(stranger, limit=1)).json()["next_cursor"]

    response = await _get(cook, cursor=theirs)

    assert response.status_code == 200
    assert {item["id"] for item in response.json()["items"]} <= set(ids)


async def test_list_needs_a_session_and_a_nickname(client: httpx.AsyncClient) -> None:
    newcomer = await new_cook(client, None)

    assert (await client.get(_path(newcomer))).status_code == 401
    assert (await _get(newcomer)).status_code == 403


@pytest.mark.parametrize("sort", SORTS)
@pytest.mark.parametrize(
    "content",
    [
        {"s": "newest", "k": "9999-12-31T23:59:59-14:00", "id": str(uuid.uuid4())},
        {"s": "title", "k": "бо\x00рщ", "id": str(uuid.uuid4())},
        {"s": "title", "k": "\ud800", "id": str(uuid.uuid4())},
        {"s": "active_time", "k": 2**31, "id": str(uuid.uuid4())},
        {},
    ],
)
async def test_forged_cursor_is_a_client_error(
    cook: Cook, sort: str, content: dict[str, Any]
) -> None:
    response = await _get(cook, sort=sort, cursor=_raw(content))

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/cursor-invalid"


async def test_cursor_belongs_to_its_sort(cook: Cook) -> None:
    await _fill(cook, 3)
    cursors = {sort: (await _get(cook, sort=sort, limit=1)).json()["next_cursor"] for sort in SORTS}

    for sort in SORTS:
        for issued_for, cursor in cursors.items():
            response = await _get(cook, sort=sort, limit=1, cursor=cursor)
            assert response.status_code == (200 if sort == issued_for else 422)


@pytest.mark.parametrize(
    ("params", "loc"),
    [
        ({"limit": 0}, "limit"),
        ({"limit": 101}, "limit"),
        ({"sort": "oldest"}, "sort"),
        ({"cursor": "a" * 2049}, "cursor"),
        ({"tag": "завтрак"}, "tag"),
        ({"max_active_time": 0}, "max_active_time"),
        ({"max_active_time": 1441}, "max_active_time"),
        ({"q": "а" * 101}, "q"),
        ({"tag_id": [str(uuid.uuid4()) for _ in range(11)]}, "tag_id"),
        ({"ingredient_id": [str(uuid.uuid4()) for _ in range(11)]}, "ingredient_id"),
        ({"category_id": [str(uuid.uuid4()) for _ in range(6)]}, "category_id"),
    ],
)
async def test_unknown_or_invalid_parameter_is_refused(
    cook: Cook, params: dict[str, Any], loc: str
) -> None:
    response = await _get(cook, **params)

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/validation-error"
    assert response.json()["errors"][0]["loc"] == ["query", loc]


async def test_largest_values_are_allowed(cook: Cook) -> None:
    response = await _get(
        cook,
        limit=100,
        max_active_time=1440,
        q="а" * 100,
        tag_id=[str(uuid.uuid4()) for _ in range(10)],
        ingredient_id=[str(uuid.uuid4()) for _ in range(10)],
        category_id=[str(uuid.uuid4()) for _ in range(5)],
    )

    assert response.status_code == 200
    assert response.json() == {"items": [], "next_cursor": None}


async def test_filter_that_is_not_an_id_is_refused(cook: Cook) -> None:
    for name in ("tag_id", "ingredient_id", "category_id"):
        response = await _get(cook, **{name: "abc"})

        assert response.status_code == 422
        assert response.json()["errors"][0]["loc"] == ["query", name, 0]


async def test_each_filter_of_the_address_is_applied(cook: Cook) -> None:
    await _fill(cook, 2)
    async with get_session_factory()() as session:
        steak = (
            await session.execute(
                select(Ingredient.id, Ingredient.category_id)
                .where(Ingredient.workspace_id.is_(None), Ingredient.category_id.is_not(None))
                .limit(1)
            )
        ).one()
    tag = await cook.send("POST", f"/api/v1/workspaces/{cook.workspace_id}/tags", {"name": "Ужин"})
    tag_id = tag.json()["id"]
    body = {
        "title": "Рагу «Домашнее»",
        "active_time_minutes": 1,
        "tag_ids": [tag_id],
        "ingredients": [{"ingredient_id": str(steak.id), "amount": "1", "unit": "g", "note": None}],
    }
    wanted = (await cook.send("POST", _path(cook), body)).json()["id"]
    await cook.send("POST", _path(cook), {"title": "Чай"})

    for params in (
        {"tag_id": [tag_id, tag_id]},
        {"ingredient_id": str(steak.id)},
        {"category_id": str(steak.category_id)},
        {"max_active_time": 1, "tag_id": tag_id},
        {"q": "домашн"},
    ):
        response = await _get(cook, **params)
        assert [item["id"] for item in response.json()["items"]] == [wanted], params
    assert len((await _get(cook, max_active_time=1)).json()["items"]) == 2


async def test_renamed_recipe_is_found_by_its_new_title_only(cook: Cook) -> None:
    created = await cook.send("POST", _path(cook), {"title": "Борщ"})
    path = f"{_path(cook)}/{created.json()['id']}"

    await cook.send("PATCH", path, {"title": {"old": "Борщ", "new": "Щи"}})

    assert (await _get(cook, q="борщ")).json()["items"] == []
    assert len((await _get(cook, q="щи")).json()["items"]) == 1


@pytest.mark.parametrize("q", ["%", "_%", "\x00", "🍲", "' OR 1=1 --"])
async def test_strange_title_query_finds_nothing_and_breaks_nothing(cook: Cook, q: str) -> None:
    await _fill(cook, 2)

    response = await _get(cook, q=q)

    assert response.status_code == 200
    assert response.json()["items"] == []


def test_recipe_list_is_described_in_openapi(app: FastAPI) -> None:
    operation = app.openapi()["paths"]["/api/v1/workspaces/{workspace_id}/recipes"]["get"]

    names = {parameter["name"] for parameter in operation["parameters"]}
    assert names >= {"workspace_id", "sort", "limit", "cursor"}
    assert names >= {"tag_id", "ingredient_id", "category_id", "max_active_time", "q"}
    assert {"200", "401", "403", "404", "422", "429", "503"} <= set(operation["responses"])
    assert "cursor-invalid" in operation["responses"]["422"]["description"]
    assert operation["summary"]
