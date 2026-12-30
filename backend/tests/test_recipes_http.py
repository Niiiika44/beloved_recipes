import uuid
from typing import Any

import httpx
import pytest
from catalog_cook import Cook, add_local, new_cook
from fastapi import FastAPI
from sqlalchemy import func, select

from app.core.db import get_session_factory
from app.modules.catalog.infrastructure.models import Ingredient, Recipe

RECIPES = "/api/v1/workspaces/{workspace_id}/recipes"


def _path(cook: Cook) -> str:
    return RECIPES.format(workspace_id=cook.workspace_id)


async def _salt() -> uuid.UUID:
    async with get_session_factory()() as session:
        found = await session.scalar(select(Ingredient.id).where(Ingredient.search_name == "соль"))
    assert found is not None
    return found


async def _recipes() -> int:
    async with get_session_factory()() as session:
        total = await session.scalar(select(func.count()).select_from(Recipe))
    return total or 0


def _line(ingredient_id: uuid.UUID, amount: Any = "1", unit: str = "g", note: Any = None) -> Any:
    return {"ingredient_id": str(ingredient_id), "amount": amount, "unit": unit, "note": note}


@pytest.fixture
async def cook(client: httpx.AsyncClient) -> Cook:
    return await new_cook(client, "cook")


async def test_created_recipe_opens_as_it_was_answered(cook: Cook) -> None:
    kimchi = await add_local(cook, "Кимчи")
    salt = await _salt()
    body = {
        "title": "  Рамен ",
        "instructions": "Сва\u00adрить",
        "active_time_minutes": 15,
        "ingredients": [_line(kimchi, 0.1, "kg", "острое"), _line(salt, None, "to_taste")],
    }

    created = await cook.send("POST", _path(cook), body)
    opened = await cook.send("GET", f"{_path(cook)}/{created.json()['id']}")

    assert created.status_code == 201
    assert created.headers["location"] == f"{_path(cook)}/{created.json()['id']}"
    assert opened.status_code == 200
    assert opened.json() == created.json()
    assert created.json() == {
        "id": created.json()["id"],
        "title": "Рамен",
        "instructions": "Сварить",
        "active_time_minutes": 15,
        "ingredients": [
            {
                "ingredient": {
                    "id": str(kimchi),
                    "name": "Кимчи",
                    "category_id": None,
                    "default_unit": None,
                    "is_local": True,
                },
                "amount": "0.100",
                "unit": "kg",
                "note": "острое",
            },
            {
                "ingredient": {
                    "id": str(salt),
                    "name": "Соль",
                    "category_id": opened.json()["ingredients"][1]["ingredient"]["category_id"],
                    "default_unit": opened.json()["ingredients"][1]["ingredient"]["default_unit"],
                    "is_local": False,
                },
                "amount": None,
                "unit": "to_taste",
                "note": None,
            },
        ],
        "tag_ids": [],
        "image": None,
    }
    assert opened.headers["cache-control"] == "no-store"


async def test_only_the_title_is_required(cook: Cook) -> None:
    created = await cook.send("POST", _path(cook), {"title": "Набросок"})

    assert created.status_code == 201
    assert (created.json()["instructions"], created.json()["active_time_minutes"]) == ("", None)
    assert created.json()["ingredients"] == []


@pytest.mark.parametrize(
    ("amount", "reason"),
    [(0, "not_positive"), (-1, "not_positive"), ("0.0001", "too_precise"), (None, "required")],
)
async def test_bad_amount_points_at_its_line(cook: Cook, amount: Any, reason: str) -> None:
    salt = await _salt()
    body = {"title": "Рамен", "ingredients": [_line(salt), _line(salt, amount)]}

    response = await cook.send("POST", _path(cook), body)

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/recipe-amount-invalid"
    assert response.json()["errors"][0]["loc"] == ["body", "ingredients", 1, "amount"]
    assert response.json()["errors"][0]["type"] == reason
    assert await _recipes() == 0


@pytest.mark.parametrize("amount", ["NaN", "1e400", '"0,1"', "true"])
async def test_amount_that_is_not_a_finite_number_is_refused(cook: Cook, amount: str) -> None:
    salt = await _salt()
    line = f'{{"ingredient_id": "{salt}", "amount": {amount}, "unit": "g", "note": null}}'

    response = await cook.client.post(
        _path(cook),
        content=f'{{"title": "Рамен", "ingredients": [{line}]}}',
        headers={**cook.headers, "Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/validation-error"
    assert response.json()["errors"][0]["loc"] == ["body", "ingredients", 0, "amount"]


async def test_line_must_spell_out_its_note(cook: Cook) -> None:
    salt = await _salt()
    line = {"ingredient_id": str(salt), "amount": "1", "unit": "g"}

    response = await cook.send("POST", _path(cook), {"title": "Рамен", "ingredients": [line]})

    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["body", "ingredients", 0, "note"]


async def test_ingredient_of_another_workspace_is_unknown(client: httpx.AsyncClient) -> None:
    cook = await new_cook(client, "cook")
    stranger = await new_cook(client, "stranger")
    foreign = await add_local(stranger, "Кимчи")
    body = {"title": "Рамен", "ingredients": [_line(await _salt()), _line(foreign)]}

    response = await cook.send("POST", _path(cook), body)

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/unknown-ingredient"
    assert response.json()["errors"][0]["loc"] == ["body", "ingredients", 1, "ingredient_id"]


async def test_recipe_of_another_workspace_is_like_a_missing_one(
    client: httpx.AsyncClient,
) -> None:
    cook = await new_cook(client, "cook")
    stranger = await new_cook(client, "stranger")
    theirs = (await stranger.send("POST", _path(stranger), {"title": "Борщ"})).json()["id"]

    foreign = await cook.send("GET", f"{_path(cook)}/{theirs}")
    missing = await cook.send("GET", f"{_path(cook)}/{uuid.uuid7()}")
    their_workspace = await cook.send("GET", f"{_path(stranger)}/{theirs}")

    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["type"] == missing.json()["type"] == "/problems/recipe-not-found"
    assert their_workspace.status_code == 404
    assert their_workspace.json()["type"] == "/problems/workspace-not-found"


async def test_recipes_need_a_session_and_a_nickname(client: httpx.AsyncClient) -> None:
    newcomer = await new_cook(client, None)

    anonymous = await client.post(_path(newcomer), json={"title": "Борщ"})
    unnamed = await newcomer.send("POST", _path(newcomer), {"title": "Борщ"})

    assert anonymous.status_code == 401
    assert unnamed.status_code == 403
    assert await _recipes() == 0


async def test_body_must_be_json_without_extra_fields(cook: Cook) -> None:
    as_text = await cook.client.post(
        _path(cook),
        content='{"title": "Борщ"}',
        headers={**cook.headers, "Content-Type": "text/plain"},
    )
    extra = await cook.send("POST", _path(cook), {"title": "Борщ", "source": "блог"})

    assert as_text.status_code == 422
    assert extra.status_code == 422
    assert await _recipes() == 0


async def test_repeated_creation_with_one_key_makes_one_recipe(cook: Cook) -> None:
    first = await cook.send("POST", _path(cook), {"title": "Борщ"}, key="recipe-1")
    again = await cook.send("POST", _path(cook), {"title": "Борщ"}, key="recipe-1")

    assert (first.status_code, again.status_code) == (201, 201)
    assert again.json() == first.json()
    assert again.headers["location"] == first.headers["location"]
    assert again.headers["idempotent-replayed"] == "true"
    assert await _recipes() == 1


async def test_ingredient_in_a_recipe_is_kept_until_the_recipe_lets_it_go(cook: Cook) -> None:
    kimchi = await add_local(cook, "Кимчи")
    miso = await add_local(cook, "Мисо")
    await cook.send("POST", _path(cook), {"title": "Рамен", "ingredients": [_line(kimchi)]})

    used = await cook.send("DELETE", f"{cook.path}/{kimchi}")
    free = await cook.send("DELETE", f"{cook.path}/{miso}")

    assert used.status_code == 409
    assert used.json()["type"] == "/problems/ingredient-in-use"
    assert free.status_code == 204
    async with get_session_factory()() as session:
        assert await session.get(Ingredient, kimchi) is not None


async def test_workspace_with_recipes_on_its_own_ingredients_can_be_deleted(cook: Cook) -> None:
    kimchi = await add_local(cook, "Кимчи")
    await cook.send("POST", _path(cook), {"title": "Рамен", "ingredients": [_line(kimchi)]})

    response = await cook.send("DELETE", f"/api/v1/workspaces/{cook.workspace_id}")

    assert response.status_code == 204
    assert await _recipes() == 0


def test_recipes_are_described_in_openapi(app: FastAPI) -> None:
    paths = app.openapi()["paths"]
    create = paths["/api/v1/workspaces/{workspace_id}/recipes"]["post"]
    read = paths["/api/v1/workspaces/{workspace_id}/recipes/{recipe_id}"]["get"]
    delete = paths["/api/v1/workspaces/{workspace_id}/ingredients/{ingredient_id}"]["delete"]

    assert create["summary"] == "Add a recipe to a workspace"
    assert "quota-exceeded" in create["responses"]["409"]["description"]
    assert "unknown-ingredient" in create["responses"]["422"]["description"]
    assert "Location" in create["responses"]["201"]["description"]
    assert read["summary"] == "Open a recipe of a workspace"
    assert "recipe" in read["responses"]["404"]["description"]
    assert "ingredient-in-use" in delete["responses"]["409"]["description"]


async def _ramen(cook: Cook, *lines: Any) -> Any:
    body = {"title": "Рамен", "instructions": "Варить", "active_time_minutes": 15}
    created = await cook.send("POST", _path(cook), {**body, "ingredients": list(lines)})
    assert created.status_code == 201
    return created.json()


def _old(recipe: Any) -> list[Any]:
    return [
        {**line, "ingredient_id": line["ingredient"]["id"], "ingredient": None}
        for line in recipe["ingredients"]
    ]


def _sent(lines: list[Any]) -> list[Any]:
    return [{key: value for key, value in line.items() if key != "ingredient"} for line in lines]


async def test_edit_of_one_field_answers_the_whole_recipe(cook: Cook) -> None:
    kimchi = await add_local(cook, "Кимчи")
    ramen = await _ramen(cook, _line(kimchi, "0.1", "kg"))
    path = f"{_path(cook)}/{ramen['id']}"

    edited = await cook.send("PATCH", path, {"title": {"old": "Рамен", "new": "Мисо-рамен"}})

    assert edited.status_code == 200
    assert edited.json() == {**ramen, "title": "Мисо-рамен"}
    assert (await cook.send("GET", path)).json() == edited.json()
    assert edited.headers["cache-control"] == "no-store"


async def test_lines_read_back_can_be_sent_as_the_old_ones(cook: Cook) -> None:
    kimchi = await add_local(cook, "Кимчи")
    salt = await _salt()
    ramen = await _ramen(cook, _line(kimchi, "0.1", "kg", "острое"), _line(salt, None, "to_taste"))
    new = [_line(salt, "5", "g", "крупная")]

    edited = await cook.send(
        "PATCH",
        f"{_path(cook)}/{ramen['id']}",
        {"ingredients": {"old": _sent(_old(ramen)), "new": new}},
    )

    assert edited.status_code == 200
    assert [
        (line["ingredient"]["id"], line["amount"]) for line in edited.json()["ingredients"]
    ] == [(str(salt), "5.000")]


async def test_field_changed_by_someone_else_is_a_conflict(cook: Cook) -> None:
    ramen = await _ramen(cook)
    path = f"{_path(cook)}/{ramen['id']}"
    await cook.send("PATCH", path, {"title": {"old": "Рамен", "new": "Мисо-рамен"}})

    late = await cook.send(
        "PATCH",
        path,
        {
            "title": {"old": "Рамен", "new": "Шио-рамен"},
            "active_time_minutes": {"old": 15, "new": 40},
        },
    )

    assert late.status_code == 409
    assert late.json()["type"] == "/problems/edit-conflict"
    assert late.json()["fields"] == ["title"]
    stored = (await cook.send("GET", path)).json()
    assert (stored["title"], stored["active_time_minutes"]) == ("Мисо-рамен", 15)


async def test_edit_without_the_old_value_is_refused(cook: Cook) -> None:
    ramen = await _ramen(cook)
    path = f"{_path(cook)}/{ramen['id']}"

    response = await cook.send("PATCH", path, {"title": {"new": "Мисо-рамен"}})
    kept = await cook.send("PATCH", path, {"title": None})

    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["body", "title", "old"]
    assert kept.status_code == 200
    assert kept.json()["title"] == "Рамен"


async def test_bad_new_line_points_at_its_place_in_the_new_lines(cook: Cook) -> None:
    salt = await _salt()
    stranger = await new_cook(cook.client, "stranger")
    foreign = await add_local(stranger, "Кимчи")
    ramen = await _ramen(cook)
    path = f"{_path(cook)}/{ramen['id']}"

    unknown = await cook.send(
        "PATCH", path, {"ingredients": {"old": [], "new": [_line(salt), _line(foreign)]}}
    )
    unparsed = await cook.send(
        "PATCH", path, {"ingredients": {"old": [], "new": [_line(salt), _line(salt, unit="spoon")]}}
    )

    assert unknown.status_code == 422
    assert unknown.json()["type"] == "/problems/unknown-ingredient"
    assert unknown.json()["errors"][0]["loc"] == ["body", "ingredients", 1, "ingredient_id"]
    assert unparsed.status_code == 422
    assert unparsed.json()["errors"][0]["loc"] == ["body", "ingredients", "new", 1, "unit"]


async def test_edit_of_a_recipe_of_another_workspace_finds_nothing(
    client: httpx.AsyncClient,
) -> None:
    cook = await new_cook(client, "cook")
    stranger = await new_cook(client, "stranger")
    theirs = await _ramen(stranger)

    response = await cook.send(
        "PATCH", f"{_path(cook)}/{theirs['id']}", {"title": {"old": "Рамен", "new": "Мой"}}
    )

    assert response.status_code == 404
    assert response.json()["type"] == "/problems/recipe-not-found"


async def test_repeated_edit_with_one_key_is_answered_once(cook: Cook) -> None:
    ramen = await _ramen(cook)
    path = f"{_path(cook)}/{ramen['id']}"
    body = {"active_time_minutes": {"old": 15, "new": 20}}

    first = await cook.send("PATCH", path, body, key="edit-1")
    again = await cook.send("PATCH", path, body, key="edit-1")

    assert (first.status_code, again.status_code) == (200, 200)
    assert again.json() == first.json()
    assert again.headers["idempotent-replayed"] == "true"


def test_recipe_edit_is_described_in_openapi(app: FastAPI) -> None:
    edit = app.openapi()["paths"]["/api/v1/workspaces/{workspace_id}/recipes/{recipe_id}"]["patch"]

    assert edit["summary"] == "Edit a recipe of a workspace"
    assert "edit-conflict" in edit["responses"]["409"]["description"]
    assert "unknown-ingredient" in edit["responses"]["422"]["description"]


async def test_deleted_recipe_is_gone_and_lets_its_ingredients_go(cook: Cook) -> None:
    kimchi = await add_local(cook, "Кимчи")
    ramen = await _ramen(cook, _line(kimchi))
    path = f"{_path(cook)}/{ramen['id']}"

    deleted = await cook.send("DELETE", path)
    opened = await cook.send("GET", path)
    again = await cook.send("DELETE", path)
    ingredient = await cook.send("DELETE", f"{cook.path}/{kimchi}")

    assert deleted.status_code == 204
    assert deleted.content == b""
    assert opened.status_code == 404
    assert again.status_code == 404
    assert again.json()["type"] == "/problems/recipe-not-found"
    assert ingredient.status_code == 204
    assert await _recipes() == 0


async def test_repeated_deletion_with_one_key_is_answered_as_the_first(cook: Cook) -> None:
    ramen = await _ramen(cook)
    path = f"{_path(cook)}/{ramen['id']}"

    first = await cook.send("DELETE", path, key="delete-1")
    again = await cook.send("DELETE", path, key="delete-1")

    assert (first.status_code, again.status_code) == (204, 204)
    assert again.headers["idempotent-replayed"] == "true"


async def test_recipe_of_another_workspace_cannot_be_deleted(client: httpx.AsyncClient) -> None:
    cook = await new_cook(client, "cook")
    stranger = await new_cook(client, "stranger")
    theirs = await _ramen(stranger)

    response = await cook.send("DELETE", f"{_path(cook)}/{theirs['id']}")

    assert response.status_code == 404
    assert response.json()["type"] == "/problems/recipe-not-found"
    assert await _recipes() == 1


def test_recipe_deletion_is_described_in_openapi(app: FastAPI) -> None:
    delete = app.openapi()["paths"]["/api/v1/workspaces/{workspace_id}/recipes/{recipe_id}"][
        "delete"
    ]

    assert delete["summary"] == "Delete a recipe of a workspace"
    assert "deleted before" in delete["responses"]["404"]["description"]


async def _new_tag(cook: Cook, name: str) -> str:
    path = _path(cook).removesuffix("/recipes") + "/tags"
    created = await cook.send("POST", path, {"name": name})
    assert created.status_code == 201
    return str(created.json()["id"])


async def test_recipe_is_created_and_edited_with_tags(cook: Cook) -> None:
    quick, breakfast, lunch = [await _new_tag(cook, name) for name in ("Быстро", "Завтрак", "Обед")]
    created = await cook.send(
        "POST", _path(cook), {"title": "Рамен", "tag_ids": [breakfast, quick, breakfast]}
    )
    path = f"{_path(cook)}/{created.json()['id']}"

    edited = await cook.send(
        "PATCH", path, {"tag_ids": {"old": [quick, breakfast], "new": [breakfast, lunch]}}
    )
    retitled = await cook.send("PATCH", path, {"title": {"old": "Рамен", "new": "Мисо"}})

    assert created.status_code == 201
    assert created.json()["tag_ids"] == [quick, breakfast]
    assert edited.status_code == 200
    assert edited.json()["tag_ids"] == [breakfast, lunch]
    assert retitled.json() == {**edited.json(), "title": "Мисо"}
    assert (await cook.send("GET", path)).json() == retitled.json()


async def test_unknown_and_foreign_tags_point_at_their_place(client: httpx.AsyncClient) -> None:
    cook, stranger = await new_cook(client, "cook"), await new_cook(client, "stranger")
    own, foreign = await _new_tag(cook, "Быстро"), await _new_tag(stranger, "Быстро")
    ramen = await _ramen(cook)
    path = f"{_path(cook)}/{ramen['id']}"

    for unknown in (foreign, str(uuid.uuid7())):
        created = await cook.send(
            "POST", _path(cook), {"title": "Борщ", "tag_ids": [own, own, unknown]}
        )
        edited = await cook.send("PATCH", path, {"tag_ids": {"old": [], "new": [own, unknown]}})
        for response, place in ((created, 2), (edited, 1)):
            assert response.status_code == 422
            assert response.json()["type"] == "/problems/unknown-tag"
            assert response.json()["errors"][0]["loc"] == ["body", "tag_ids", place]

    assert await _recipes() == 1
    assert (await cook.send("GET", path)).json() == ramen


async def test_eleventh_tag_is_refused(cook: Cook) -> None:
    tag_ids = [await _new_tag(cook, f"тег {number}") for number in range(11)]
    full = await cook.send("POST", _path(cook), {"title": "Рамен", "tag_ids": tag_ids[:10]})

    created = await cook.send("POST", _path(cook), {"title": "Борщ", "tag_ids": tag_ids})
    edited = await cook.send(
        "PATCH",
        f"{_path(cook)}/{full.json()['id']}",
        {"tag_ids": {"old": [], "new": [tag_ids[10]]}},
    )

    for response in (created, edited):
        assert response.status_code == 422
        assert response.json()["type"] == "/problems/too-many-tags"
        assert response.json()["errors"][0]["loc"] == ["body", "tag_ids"]


async def test_deleted_tag_leaves_the_card_and_an_open_form_can_still_be_saved(
    cook: Cook,
) -> None:
    quick, lunch = await _new_tag(cook, "Быстро"), await _new_tag(cook, "Обед")
    created = await cook.send("POST", _path(cook), {"title": "Рамен", "tag_ids": [quick]})
    path = f"{_path(cook)}/{created.json()['id']}"

    await cook.send("DELETE", _path(cook).removesuffix("/recipes") + f"/tags/{quick}")
    opened = await cook.send("GET", path)
    saved = await cook.send("PATCH", path, {"tag_ids": {"old": [quick], "new": [quick, lunch]}})

    assert opened.json()["tag_ids"] == []
    assert saved.status_code == 200
    assert saved.json()["tag_ids"] == [lunch]


def test_tag_problems_are_described_in_openapi(app: FastAPI) -> None:
    paths = app.openapi()["paths"]
    create = paths["/api/v1/workspaces/{workspace_id}/recipes"]["post"]
    edit = paths["/api/v1/workspaces/{workspace_id}/recipes/{recipe_id}"]["patch"]

    for operation in (create, edit):
        assert "unknown-tag" in operation["responses"]["422"]["description"]
        assert "too-many-tags" in operation["responses"]["422"]["description"]
