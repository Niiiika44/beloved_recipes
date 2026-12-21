import uuid
from typing import Any

import httpx
import pytest
import structlog
from catalog_cook import INGREDIENTS, Cook, add_local, new_cook
from fastapi import FastAPI
from sqlalchemy import func, select

from app.core.db import get_session_factory
from app.modules.catalog.infrastructure.models import Ingredient
from scripts.build_ingredient_seed import category_id, ingredient_id

PROBLEM_JSON = "application/problem+json"
POTATO = ingredient_id("potato")
SAUCES = category_id("sauces")
KIMCHI = {"name": "Кимчи", "category_id": SAUCES, "default_unit": "g"}
ONE = f"{INGREDIENTS}/{{ingredient_id}}"


@pytest.fixture
async def anna(client: httpx.AsyncClient) -> Cook:
    return await new_cook(client, "anna")


@pytest.fixture
async def boris(client: httpx.AsyncClient) -> Cook:
    return await new_cook(client, "boris")


async def _create(cook: Cook, **body: Any) -> dict[str, Any]:
    response = await cook.send("POST", cook.path, body or KIMCHI)
    assert response.status_code == 201
    created: dict[str, Any] = response.json()
    return created


async def _listed(cook: Cook) -> list[dict[str, Any]]:
    response = await cook.send("GET", f"{cook.path}/local")
    assert response.status_code == 200
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def _problem(response: httpx.Response, status: int, kind: str) -> dict[str, Any]:
    body: dict[str, Any] = response.json()
    assert response.status_code == status
    assert response.headers["content-type"] == PROBLEM_JSON
    assert body["type"] == f"/problems/{kind}"
    return body


async def test_created_ingredient_is_returned_listed_and_found(anna: Cook, boris: Cook) -> None:
    response = await anna.send("POST", anna.path, KIMCHI | {"name": "  Кимчи "})

    created = response.json()
    assert response.status_code == 201
    assert created == {**KIMCHI, "id": created["id"], "is_local": True}
    assert response.headers["location"] == f"{anna.path}/{created['id']}"
    assert response.headers["cache-control"] == "no-store"
    assert await _listed(anna) == [created]
    assert await anna.names("ким") == ["Кимчи"]
    assert await _listed(boris) == []
    assert await boris.names("ким") == []


async def test_only_the_name_is_required(anna: Cook) -> None:
    created = await _create(anna, name="Соус дачный")

    assert (created["category_id"], created["default_unit"]) == (None, None)


@pytest.mark.parametrize("name", ["КАРТОФЕЛЬ", "картошка"], ids=["shared_name", "shared_alias"])
async def test_name_of_a_shared_ingredient_is_a_conflict_pointing_to_it(
    anna: Cook, name: str
) -> None:
    response = await anna.send("POST", anna.path, {"name": name})

    assert _problem(response, 409, "ingredient-exists")["existing_id"] == POTATO
    assert await _listed(anna) == []


async def test_own_name_is_a_conflict_only_in_its_workspace(anna: Cook, boris: Cook) -> None:
    created = await _create(anna)

    response = await anna.send("POST", anna.path, {"name": "кимчи"})

    assert _problem(response, 409, "ingredient-exists")["existing_id"] == created["id"]
    assert (await _create(boris))["id"] != created["id"]


async def test_three_hundred_and_first_ingredient_is_refused(anna: Cook) -> None:
    async with get_session_factory()() as session:
        session.add_all(
            Ingredient(name=f"п{number}", search_name=f"п{number}", workspace_id=anna.workspace_id)
            for number in range(299)
        )
        await session.commit()
    await _create(anna)

    response = await anna.send("POST", anna.path, {"name": "Лишний"})

    body = _problem(response, 409, "quota-exceeded")
    assert (body["quota"], body["limit"]) == ("local_ingredients", 300)
    assert len(await _listed(anna)) == 300


@pytest.mark.parametrize(
    ("body", "kind", "location"),
    [
        ({"name": "  "}, "ingredient-name-invalid", ["body", "name"]),
        ({"name": "я" * 101}, "ingredient-name-invalid", ["body", "name"]),
        ({"name": None}, "validation-error", ["body", "name"]),
        ({}, "validation-error", ["body", "name"]),
        ({"name": "Соус", "default_unit": "cup"}, "validation-error", ["body", "default_unit"]),
        ({"name": "Соус", "is_local": False}, "validation-error", ["body", "is_local"]),
        ({"name": "Соус", "category_id": POTATO}, "category-not-found", ["body", "category_id"]),
    ],
    ids=["blank", "long", "null_name", "no_name", "unit", "extra_field", "category"],
)
async def test_bad_ingredient_is_refused(
    anna: Cook, body: dict[str, Any], kind: str, location: list[str]
) -> None:
    response = await anna.send("POST", anna.path, body)

    assert [error["loc"] for error in _problem(response, 422, kind)["errors"]] == [location]
    assert await _listed(anna) == []


async def test_json_sent_as_plain_text_is_refused(anna: Cook) -> None:
    response = await anna.client.post(
        anna.path,
        content='{"name": "Соус"}',
        headers={**anna.headers, "Content-Type": "text/plain"},
    )

    assert response.status_code == 422
    assert await _listed(anna) == []


async def test_edit_changes_only_what_was_sent(anna: Cook) -> None:
    created = await _create(anna)
    path = f"{anna.path}/{created['id']}"

    renamed = await anna.send("PATCH", path, {"name": "Кимчи острые"})
    cleared = await anna.send("PATCH", path, {"category_id": None})
    untouched = await anna.send("PATCH", path, {})

    assert renamed.status_code == cleared.status_code == untouched.status_code == 200
    assert renamed.json() == {**created, "name": "Кимчи острые"}
    assert cleared.json() == {**created, "name": "Кимчи острые", "category_id": None}
    assert untouched.json() == cleared.json()
    assert await _listed(anna) == [cleared.json()]


async def test_rename_moves_the_ingredient_in_search(anna: Cook) -> None:
    created = await _create(anna)

    await anna.send("PATCH", f"{anna.path}/{created['id']}", {"name": "Чимчи"})

    assert await anna.names("ким") == []
    assert await anna.names("чим") == ["Чимчи"]


async def test_name_cannot_be_removed(anna: Cook) -> None:
    created = await _create(anna)

    response = await anna.send("PATCH", f"{anna.path}/{created['id']}", {"name": None})

    _problem(response, 422, "validation-error")
    assert await _listed(anna) == [created]


async def test_rename_to_a_shared_name_is_a_conflict(anna: Cook) -> None:
    created = await _create(anna)

    response = await anna.send("PATCH", f"{anna.path}/{created['id']}", {"name": "Картофель"})

    assert _problem(response, 409, "ingredient-exists")["existing_id"] == POTATO


async def test_deleted_ingredient_is_gone_and_its_name_is_free(anna: Cook) -> None:
    created = await _create(anna)
    path = f"{anna.path}/{created['id']}"

    first = await anna.send("DELETE", path)
    second = await anna.send("DELETE", path)

    assert (first.status_code, first.content) == (204, b"")
    _problem(second, 404, "ingredient-not-found")
    assert await _listed(anna) == []
    await _create(anna)


@pytest.mark.parametrize(("method", "body"), [("PATCH", {"name": "Соус"}), ("DELETE", None)])
async def test_shared_ingredient_is_read_only(
    anna: Cook, method: str, body: dict[str, str] | None
) -> None:
    response = await anna.send(method, f"{anna.path}/{POTATO}", body)

    _problem(response, 403, "ingredient-read-only")
    assert "Картофель" in await anna.names("картоф")


@pytest.mark.parametrize(("method", "body"), [("PATCH", {"name": "Соус"}), ("DELETE", None)])
async def test_foreign_ingredient_cannot_be_reached(
    anna: Cook, boris: Cook, method: str, body: dict[str, str] | None
) -> None:
    created = await _create(anna)

    through_own = await boris.send(method, f"{boris.path}/{created['id']}", body)
    through_foreign = await boris.send(method, f"{anna.path}/{created['id']}", body)

    _problem(through_own, 404, "ingredient-not-found")
    _problem(through_foreign, 404, "workspace-not-found")
    assert await _listed(anna) == [created]


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("POST", "", KIMCHI),
        ("GET", "/local", None),
        ("PATCH", f"/{POTATO}", {"name": "Соус"}),
        ("DELETE", f"/{POTATO}", None),
    ],
    ids=["create", "list", "edit", "delete"],
)
async def test_endpoints_need_a_member_with_a_nickname(
    anna: Cook, boris: Cook, client: httpx.AsyncClient, method: str, suffix: str, body: Any
) -> None:
    nameless = await new_cook(client, None)

    anonymous = await client.request(method, anna.path + suffix, json=body)
    stranger = await boris.send(method, anna.path + suffix, body)
    without_nickname = await nameless.send(method, nameless.path + suffix, body)

    assert anonymous.status_code == 401
    _problem(stranger, 404, "workspace-not-found")
    _problem(without_nickname, 403, "nickname-required")


async def test_stranger_is_refused_before_the_key_is_looked_at(anna: Cook, boris: Cook) -> None:
    response = await boris.send("POST", anna.path, KIMCHI, key="bad key")

    _problem(response, 404, "workspace-not-found")


async def test_repeated_creation_with_one_key_makes_one_ingredient(anna: Cook) -> None:
    first = await anna.send("POST", anna.path, KIMCHI, key="kimchi-1")
    again = await anna.send("POST", anna.path, KIMCHI, key="kimchi-1")

    assert (first.status_code, again.status_code) == (201, 201)
    assert again.content == first.content
    assert again.headers["location"] == first.headers["location"]
    assert again.headers["idempotent-replayed"] == "true"
    assert len(await _listed(anna)) == 1


async def test_repeated_edit_and_deletion_with_one_key_are_replayed(anna: Cook) -> None:
    created = await _create(anna)
    path = f"{anna.path}/{created['id']}"

    edits = [await anna.send("PATCH", path, {"name": "Соус"}, key="edit-1") for _ in range(2)]
    deletions = [await anna.send("DELETE", path, key="delete-1") for _ in range(2)]

    assert [response.status_code for response in edits] == [200, 200]
    assert [response.status_code for response in deletions] == [204, 204]
    assert edits[1].headers["idempotent-replayed"] == "true"
    assert deletions[1].headers["idempotent-replayed"] == "true"


async def test_changes_are_audited_without_names(anna: Cook) -> None:
    with structlog.testing.capture_logs() as records:
        created = await _create(anna)
        path = f"{anna.path}/{created['id']}"
        await anna.send("PATCH", path, {"name": "Соус дачный"})
        await anna.send("DELETE", path)

    audited = [record for record in records if record["event"].startswith("audit.")]
    assert [record["event"] for record in audited] == [
        "audit.ingredient_created",
        "audit.ingredient_updated",
        "audit.ingredient_deleted",
    ]
    for record in audited:
        assert record["ingredient_id"] == created["id"]
        assert record["user_id"] == str(anna.user_id)
        assert record["workspace_id"] == str(anna.workspace_id)
    assert "Кимчи" not in str(records)
    assert "дачный" not in str(records)


async def test_ingredients_leave_with_their_workspace_and_the_seed_stays(anna: Cook) -> None:
    await add_local(anna, "Кимчи")
    async with get_session_factory()() as session:
        shared = await session.scalar(
            select(func.count()).select_from(Ingredient).where(Ingredient.workspace_id.is_(None))
        )

    response = await anna.send("DELETE", f"/api/v1/workspaces/{anna.workspace_id}")

    async with get_session_factory()() as session:
        left = await session.scalar(select(func.count()).select_from(Ingredient))
    assert response.status_code == 204
    assert left == shared


def test_openapi_documents_own_ingredients(app: FastAPI) -> None:
    schema = app.openapi()
    paths = schema["paths"]
    common = {"401", "403", "404", "422", "429", "503"}
    changes = schema["components"]["schemas"]["UpdateIngredientRequest"]

    assert set(paths[INGREDIENTS]["post"]["responses"]) == common | {"201", "409"}
    assert set(paths[f"{INGREDIENTS}/local"]["get"]["responses"]) == common | {"200"}
    assert set(paths[ONE]["patch"]["responses"]) == common | {"200", "409"}
    assert set(paths[ONE]["delete"]["responses"]) == common | {"204", "409"}
    assert "ingredient-exists" in paths[INGREDIENTS]["post"]["responses"]["409"]["description"]
    assert "ingredient-read-only" in paths[ONE]["patch"]["responses"]["403"]["description"]
    assert "required" not in changes


async def test_unknown_ids_are_not_ids(anna: Cook) -> None:
    response = await anna.send("PATCH", f"{anna.path}/{uuid.uuid4()}x", {"name": "Соус"})

    _problem(response, 422, "validation-error")
