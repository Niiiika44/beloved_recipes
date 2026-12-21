import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.text import search_key
from app.modules.catalog.domain.enums import Unit
from app.modules.catalog.infrastructure.models import Ingredient, IngredientAlias
from app.modules.catalog.infrastructure.repositories.ingredient_categories import (
    SqlCategoryRepository,
)
from app.modules.catalog.infrastructure.repositories.ingredients import SqlIngredientRepository
from app.modules.catalog.service.dto import IngredientDTO
from app.modules.identity.infrastructure.models import User, Workspace
from scripts.build_ingredient_seed import category_id, ingredient_id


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


POTATO = uuid.UUID(ingredient_id("potato"))
SAUCES = uuid.UUID(category_id("sauces"))


async def _user(session: AsyncSession) -> uuid.UUID:
    user = User(email=f"{uuid.uuid4().hex}@example.com", display_name="Cook")
    session.add(user)
    await session.flush()
    return user.id


@pytest.mark.parametrize("key", ["картофель", "картошка"], ids=["name", "alias"])
async def test_shared_name_and_alias_are_taken_everywhere(session: AsyncSession, key: str) -> None:
    assert await SqlIngredientRepository(session).find_conflict(uuid.uuid7(), key) == POTATO


async def test_own_name_is_taken_only_in_its_workspace(session: AsyncSession) -> None:
    mine = await _workspace(session)
    foreign = await _workspace(session)
    kimchi = await _local(session, mine, "Кимчи")
    session.add(IngredientAlias(ingredient_id=kimchi.id, alias="чимчи", search_alias="чимчи"))
    await session.flush()
    ingredients = SqlIngredientRepository(session)

    assert await ingredients.find_conflict(mine, "кимчи") == kimchi.id
    assert await ingredients.find_conflict(foreign, "кимчи") is None
    assert await ingredients.find_conflict(foreign, "чимчи") is None


@pytest.mark.parametrize("key", ["карто", "картофел_", "репа"])
async def test_only_the_whole_name_is_taken(session: AsyncSession, key: str) -> None:
    assert await SqlIngredientRepository(session).find_conflict(uuid.uuid7(), key) is None


async def test_name_taken_twice_still_gives_one_answer(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    own = await _local(session, workspace_id, "Картофель")

    found = await SqlIngredientRepository(session).find_conflict(workspace_id, "картофель")

    assert found in (POTATO, own.id)


async def test_counts_only_own_ingredients(session: AsyncSession) -> None:
    mine = await _workspace(session)
    foreign = await _workspace(session)
    for workspace_id, name in ((mine, "Кимчи"), (mine, "Соус"), (foreign, "Кимчи")):
        await _local(session, workspace_id, name)
    ingredients = SqlIngredientRepository(session)

    assert await ingredients.count_local(mine) == 2
    assert await ingredients.count_local(uuid.uuid7()) == 0


async def test_created_ingredient_keeps_everything_it_was_given(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    user_id = await _user(session)

    created_id = await SqlIngredientRepository(session).create_local(
        workspace_id, user_id, "Мёд лесной", "мед лесной", SAUCES, Unit.TBSP
    )

    row = (
        await session.execute(select(Ingredient).where(Ingredient.id == created_id))
    ).scalar_one()
    assert (row.name, row.search_name) == ("Мёд лесной", "мед лесной")
    assert (row.workspace_id, row.created_by) == (workspace_id, user_id)
    assert (row.category_id, row.default_unit) == (SAUCES, Unit.TBSP)
    assert row.created_at is not None


async def _is_locked(ingredient_id: uuid.UUID) -> bool:
    async with get_session_factory()() as other:
        try:
            await other.execute(
                text("SELECT 1 FROM ingredients WHERE id = :id FOR UPDATE NOWAIT"),
                {"id": ingredient_id},
            )
        except DBAPIError as error:
            if "could not obtain lock" not in str(error):
                raise
            return True
        finally:
            await other.rollback()
    return False


async def test_shared_ingredient_is_never_locked_for_an_edit(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    ingredients = SqlIngredientRepository(session)

    assert await ingredients.get_local_for_update(workspace_id, POTATO) is None
    assert await ingredients.is_global(POTATO)
    assert not await _is_locked(POTATO)


async def test_own_ingredient_is_locked_for_an_edit(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    kimchi = await _local(session, workspace_id, "Кимчи", Unit.G)
    kimchi_id = kimchi.id
    await session.commit()
    ingredients = SqlIngredientRepository(session)
    try:
        found = await ingredients.get_local_for_update(workspace_id, kimchi_id)
        locked = await _is_locked(kimchi_id)
    finally:
        await session.rollback()
        await session.execute(text("DELETE FROM workspaces"))
        await session.commit()

    assert found == IngredientDTO(
        id=kimchi_id, name="Кимчи", category_id=None, default_unit=Unit.G, is_local=True
    )
    assert locked


async def test_foreign_ingredient_is_not_found_for_an_edit(session: AsyncSession) -> None:
    mine = await _workspace(session)
    foreign = await _local(session, await _workspace(session), "Кимчи")

    assert await SqlIngredientRepository(session).get_local_for_update(mine, foreign.id) is None


async def test_only_existing_ingredients_without_a_workspace_are_shared(
    session: AsyncSession,
) -> None:
    kimchi = await _local(session, await _workspace(session), "Кимчи")
    ingredients = SqlIngredientRepository(session)

    assert await ingredients.is_global(POTATO) is True
    assert await ingredients.is_global(kimchi.id) is False
    assert await ingredients.is_global(uuid.uuid7()) is False


async def test_update_returns_what_is_stored_even_after_a_read(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    kimchi = await _local(session, workspace_id, "Кимчи", Unit.G)
    ingredients = SqlIngredientRepository(session)
    await ingredients.get_local_for_update(workspace_id, kimchi.id)

    updated = await ingredients.update_local(kimchi.id, "Соус", "соус", SAUCES, None)

    stored = await session.execute(
        text("SELECT name, search_name, category_id, default_unit FROM ingredients WHERE id = :id"),
        {"id": kimchi.id},
    )
    assert updated == IngredientDTO(
        id=kimchi.id, name="Соус", category_id=SAUCES, default_unit=None, is_local=True
    )
    assert tuple(stored.one()) == ("Соус", "соус", SAUCES, None)


async def test_deletes_own_ingredients_and_never_shared_ones(session: AsyncSession) -> None:
    kimchi = await _local(session, await _workspace(session), "Кимчи")
    ingredients = SqlIngredientRepository(session)

    await ingredients.delete_local(kimchi.id)
    await ingredients.delete_local(POTATO)

    left = await session.scalars(
        select(Ingredient.id).where(Ingredient.id.in_([kimchi.id, POTATO]))
    )
    assert left.all() == [POTATO]


async def test_own_ingredients_are_listed_by_the_russian_alphabet(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    for name in ("Tabasco", "Иванушка", "Иван чай", "Ёжик", "Еда"):
        await _local(session, workspace_id, name)
    await _local(session, await _workspace(session), "Абрикосовое чудо")
    ingredients = SqlIngredientRepository(session)

    listed = await ingredients.list_local(workspace_id, 10)

    assert [item.name for item in listed] == ["Еда", "Ёжик", "Иван чай", "Иванушка", "Tabasco"]
    assert [item.name for item in await ingredients.list_local(workspace_id, 2)] == ["Еда", "Ёжик"]


async def test_category_exists_only_if_it_is_stored(session: AsyncSession) -> None:
    categories = SqlCategoryRepository(session)

    assert await categories.exists(SAUCES) is True
    assert await categories.exists(uuid.uuid7()) is False
