import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.text import search_key
from app.modules.catalog.domain.enums import Unit
from app.modules.catalog.infrastructure.models import Ingredient, IngredientAlias
from app.modules.catalog.infrastructure.repositories.ingredients import SqlIngredientRepository
from app.modules.identity.infrastructure.models import Workspace


@pytest.fixture
async def session(migrated_schema: None) -> AsyncIterator[AsyncSession]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    async with get_session_factory()() as opened:
        yield opened
        await opened.rollback()

    await dispose_engine()


async def _workspace(session: AsyncSession) -> uuid.UUID:
    workspace = Workspace(name="Дом")
    session.add(workspace)
    await session.flush()
    return workspace.id


async def _local(
    session: AsyncSession, workspace_id: uuid.UUID, name: str, unit: Unit | None = None
) -> Ingredient:
    ingredient = Ingredient(
        name=name, search_name=search_key(name), workspace_id=workspace_id, default_unit=unit
    )
    session.add(ingredient)
    await session.flush()
    return ingredient


async def _names(
    session: AsyncSession, workspace_id: uuid.UUID, prefix: str, limit: int = 20
) -> list[str]:
    found = await SqlIngredientRepository(session).search(workspace_id, prefix, limit)
    return [match.ingredient.name for match in found]


@pytest.mark.parametrize(
    ("prefix", "found", "missed"),
    [
        ("карто", "Картофель", "Крахмал кукурузный"),
        ("филе", "Куриное филе", "Куриные бёдра"),
        ("поре", "Лук-порей", "Лук красный"),
        ("сол", "Соль", "Фасоль"),
        ("овый со", "", "Соевый соус"),
    ],
    ids=["name_start", "after_space", "after_hyphen", "not_inside_a_word", "not_inside_a_phrase"],
)
async def test_finds_the_beginning_of_a_word(
    session: AsyncSession, prefix: str, found: str, missed: str
) -> None:
    names = await _names(session, uuid.uuid7(), prefix)

    assert missed not in names
    assert (found in names) if found else (names == [])


async def test_alias_is_returned_as_it_is_written(session: AsyncSession) -> None:
    [match] = await SqlIngredientRepository(session).search(uuid.uuid7(), "семга", 10)

    assert match.ingredient.name == "Лосось"
    assert match.matched_alias == "сёмга"
    assert match.ingredient.is_local is False
    assert match.ingredient.default_unit is Unit.G
    assert match.ingredient.category_id is not None


async def test_own_ingredient_is_marked_as_local(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    kimchi = await _local(session, workspace_id, "Кимчи", Unit.TBSP)

    [match] = await SqlIngredientRepository(session).search(workspace_id, "кимч", 10)

    assert match.ingredient.id == kimchi.id
    assert match.ingredient.is_local is True
    assert match.ingredient.default_unit is Unit.TBSP
    assert match.ingredient.category_id is None
    assert match.matched_alias is None


async def test_ingredients_of_another_workspace_are_never_found(session: AsyncSession) -> None:
    mine = await _workspace(session)
    foreign = await _workspace(session)
    secret = await _local(session, foreign, "Кимчи")
    session.add(IngredientAlias(ingredient_id=secret.id, alias="чимчи", search_alias="чимчи"))
    await session.flush()

    assert await _names(session, foreign, "кимчи") == ["Кимчи"]
    assert await _names(session, mine, "кимчи") == []
    assert await _names(session, mine, "чимчи") == []


@pytest.mark.parametrize("prefix", ["%", "_", "к%", "к_", "\\", "/"])
async def test_wildcards_in_the_query_mean_themselves(session: AsyncSession, prefix: str) -> None:
    assert await _names(session, uuid.uuid7(), prefix) == []


@pytest.mark.parametrize(
    ("prefix", "name"),
    [("33%", "Сливки 33%"), ("a_b", "a_b"), ("c/d", "c/d"), ("e\\f", "e\\f")],
    ids=["percent", "underscore", "slash", "backslash"],
)
async def test_special_characters_of_a_name_can_be_searched(
    session: AsyncSession, prefix: str, name: str
) -> None:
    workspace_id = await _workspace(session)
    for stored in (name, "Сливки 330", "axb", "cxd", "exf"):
        await _local(session, workspace_id, stored)

    assert await _names(session, workspace_id, prefix) == [name]


async def test_shared_ingredients_do_not_crowd_out_own_ones(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    await _local(session, workspace_id, "Кимчи")

    names = await _names(session, workspace_id, "к", limit=2)

    assert names[:3] == ["Кабачок", "Какао", "Кимчи"]


async def test_limit_drops_the_middle_of_names_first(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    for name in ("Арбуз цукатный", "Батат цукатный", "Цукаты"):
        await _local(session, workspace_id, name)

    names = await _names(session, workspace_id, "цука", limit=2)

    assert names == ["Цукаты", "Арбуз цукатный"]


async def test_limit_drops_the_middle_of_aliases_first(session: AsyncSession) -> None:
    ingredient = Ingredient(name="Щщ", search_name="щщ")
    session.add(ingredient)
    await session.flush()
    for alias in ("арбуз цукатный", "батат цукатный", "цукаты"):
        session.add(IngredientAlias(ingredient_id=ingredient.id, alias=alias, search_alias=alias))
    await session.flush()

    found = await SqlIngredientRepository(session).search(uuid.uuid7(), "цука", 2)

    assert [match.matched_alias for match in found] == ["цукаты", "арбуз цукатный"]


async def test_repeated_searches_on_one_connection_stay_correct(session: AsyncSession) -> None:
    expected = {"соль": "Соль", "мед": "Мёд", "филе": "Куриное филе", "поре": "Лук-порей"}

    for _ in range(4):
        for prefix, name in expected.items():
            assert name in await _names(session, uuid.uuid7(), prefix)
