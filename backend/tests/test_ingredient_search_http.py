import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.redis import get_redis
from app.core.text import search_key
from app.modules.catalog.infrastructure.models import Ingredient
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.infrastructure.models import Membership, User, Workspace
from app.modules.identity.infrastructure.redis_session_store import RedisSessionStore
from scripts.build_ingredient_seed import category_id, ingredient_id

PATH = "/api/v1/workspaces/{workspace_id}/ingredients"
PROBLEM_JSON = "application/problem+json"


@dataclass(frozen=True)
class Cook:
    workspace_id: uuid.UUID
    headers: dict[str, str]
    client: httpx.AsyncClient

    async def search(self, workspace_id: uuid.UUID | str | None = None, **params: Any) -> Any:
        path = PATH.format(workspace_id=workspace_id or self.workspace_id)
        return await self.client.get(path, params=params, headers=self.headers)

    async def names(self, q: str, **params: Any) -> list[str]:
        response = await self.search(q=q, **params)
        assert response.status_code == 200
        return [item["name"] for item in response.json()["items"]]


async def _cook(client: httpx.AsyncClient, nickname: str | None) -> Cook:
    async with get_session_factory()() as session:
        user = User(email=f"{uuid.uuid4().hex}@example.com", display_name="Cook", nickname=nickname)
        workspace = Workspace(name="Дом")
        session.add_all([user, workspace])
        await session.flush()
        session.add(
            Membership(user_id=user.id, workspace_id=workspace.id, role=WorkspaceRole.OWNER)
        )
        await session.commit()
    settings = get_settings().session
    store = RedisSessionStore(
        client=get_redis(),
        idle_ttl_seconds=settings.idle_ttl_seconds,
        absolute_ttl_seconds=settings.absolute_ttl_seconds,
        operation_timeout_seconds=settings.operation_timeout_seconds,
        now=lambda: datetime.now(UTC),
    )
    token = await store.create(user.id, user.credentials_version)
    return Cook(workspace.id, {"Cookie": f"{settings.cookie_name}={token}"}, client)


@pytest.fixture
async def anna(client: httpx.AsyncClient) -> Cook:
    return await _cook(client, "anna")


@pytest.fixture
async def boris(client: httpx.AsyncClient) -> Cook:
    return await _cook(client, "boris")


async def _add_local(cook: Cook, name: str) -> uuid.UUID:
    async with get_session_factory()() as session:
        ingredient = Ingredient(
            name=name, search_name=search_key(name), workspace_id=cook.workspace_id
        )
        session.add(ingredient)
        await session.commit()
        return ingredient.id


async def test_shows_what_was_found_and_by_which_alias(anna: Cook) -> None:
    response = await anna.search(q="картош")

    [item] = response.json()["items"]
    assert response.status_code == 200
    assert set(response.json()) == {"items"}
    assert item == {
        "id": ingredient_id("potato"),
        "category_id": category_id("vegetables"),
        "name": "Картофель",
        "default_unit": "g",
        "is_local": False,
        "matched_alias": "картошка",
    }
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("q", "names"),
    [
        ("МЁД", ["Мёд"]),
        ("мед", ["Мёд"]),
        ("сол", ["Соль", "Огурцы солёные"]),
        (
            "лук",
            ["Лук репчатый", "Лук зелёный", "Лук красный", "Лук-порей"],
        ),
        (
            "соус",
            ["Соус песто", "Соус терияки", "Соус чили", "Соевый соус", "Томатный соус"],
        ),
        ("", []),
        ("   ", []),
        ("%", []),
        ("_", []),
        ("кар\x00", []),
    ],
    ids=[
        "yo_and_case",
        "without_yo",
        "not_inside_a_word",
        "exact_alias_first",
        "name_start_before_other_words",
        "empty",
        "blank",
        "percent",
        "underscore",
        "nul",
    ],
)
async def test_finds_seeded_ingredients(anna: Cook, q: str, names: list[str]) -> None:
    assert await anna.names(q) == names


async def test_own_ingredient_is_found_only_in_its_workspace(anna: Cook, boris: Cook) -> None:
    own_id = await _add_local(anna, "Иван-чай")

    response = await anna.search(q="иван")

    assert response.json()["items"] == [
        {
            "id": str(own_id),
            "name": "Иван-чай",
            "category_id": None,
            "default_unit": None,
            "is_local": True,
            "matched_alias": None,
        }
    ]
    assert await anna.names("чай") == ["Чай", "Чай зелёный", "Иван-чай"]
    assert await boris.names("иван") == []


async def test_returns_ten_ingredients_unless_asked_otherwise(anna: Cook) -> None:
    assert len(await anna.names("к")) == 10
    assert len(await anna.names("к", limit=1)) == 1
    assert len(await anna.names("к", limit=20)) == 20


@pytest.mark.parametrize(
    ("params", "location"),
    [
        ({}, ["query", "q"]),
        ({"q": "я" * 101}, ["query", "q"]),
        ({"q": "к", "limit": 0}, ["query", "limit"]),
        ({"q": "к", "limit": 21}, ["query", "limit"]),
    ],
    ids=["no_query", "long_query", "zero_limit", "big_limit"],
)
async def test_refuses_bad_parameters(
    anna: Cook, params: dict[str, Any], location: list[str]
) -> None:
    response = await anna.search(**params)

    assert response.status_code == 422
    assert response.headers["content-type"] == PROBLEM_JSON
    assert [error["loc"] for error in response.json()["errors"]] == [location]


async def test_query_may_be_as_long_as_a_name(anna: Cook) -> None:
    longest = "я" * 100
    await _add_local(anna, longest)

    assert await anna.names(longest) == [longest]


async def test_stranger_cannot_tell_the_workspace_from_a_missing_one(
    anna: Cook, boris: Cook
) -> None:
    foreign = await boris.search(anna.workspace_id, q="соль")
    missing = await boris.search(uuid.uuid7(), q="соль")

    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["type"] == missing.json()["type"] == "/problems/workspace-not-found"
    assert foreign.json()["detail"] == missing.json()["detail"]


async def test_search_needs_a_nickname(client: httpx.AsyncClient) -> None:
    nameless = await _cook(client, None)

    response = await nameless.search(q="соль")

    assert response.status_code == 403
    assert response.json()["type"] == "/problems/nickname-required"


async def test_search_needs_a_session(anna: Cook, client: httpx.AsyncClient) -> None:
    response = await client.get(PATH.format(workspace_id=anna.workspace_id), params={"q": "соль"})

    assert response.status_code == 401


def test_openapi_documents_the_search(app: FastAPI) -> None:
    schema = app.openapi()
    operation = schema["paths"][PATH]["get"]
    parameters = {item["name"]: item for item in operation["parameters"]}

    assert operation["summary"]
    assert set(operation["responses"]) == {"200", "401", "403", "404", "422", "429", "503"}
    assert parameters["q"]["required"] is True
    assert parameters["q"]["schema"]["maxLength"] == 100
    assert parameters["limit"]["schema"]["maximum"] == 20
    assert parameters["limit"]["schema"]["default"] == 10
    assert set(schema["components"]["schemas"]["IngredientMatchResponse"]["required"]) == {
        "id",
        "name",
        "category_id",
        "default_unit",
        "is_local",
        "matched_alias",
    }
