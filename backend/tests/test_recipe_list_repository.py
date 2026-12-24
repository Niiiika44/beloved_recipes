import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.text import search_key
from app.modules.catalog.domain.enums import RecipeSort
from app.modules.catalog.domain.recipes import title_key
from app.modules.catalog.infrastructure.models import Recipe, RecipeTag, Tag
from app.modules.catalog.infrastructure.repositories.recipes import SqlRecipeRepository
from app.modules.catalog.service.dto import RecipeCursorDTO, RecipeFiltersDTO, RecipeSummaryDTO
from app.modules.identity.infrastructure.models import Workspace

NO_FILTERS = RecipeFiltersDTO((), (), (), None)
START = datetime(2026, 12, 24, 12, tzinfo=UTC)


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


async def _add(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    title: str = "Борщ",
    minutes: int | None = None,
    created_at: datetime = START,
) -> uuid.UUID:
    recipe = Recipe(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        title=title,
        search_title=title_key(title),
        instructions="",
        active_time_minutes=minutes,
        created_at=created_at,
    )
    session.add(recipe)
    await session.flush()
    return recipe.id


def _cursor(recipe: RecipeSummaryDTO, sort: RecipeSort) -> RecipeCursorDTO:
    keys: dict[RecipeSort, datetime | str | int | None] = {
        RecipeSort.NEWEST: recipe.created_at,
        RecipeSort.TITLE: recipe.title,
        RecipeSort.ACTIVE_TIME: recipe.active_time_minutes,
    }
    return RecipeCursorDTO(key=keys[sort], id=recipe.id)


async def _walk(
    session: AsyncSession, workspace_id: uuid.UUID, sort: RecipeSort, size: int
) -> list[RecipeSummaryDTO]:
    repository = SqlRecipeRepository(session)
    walked: list[RecipeSummaryDTO] = []
    after = None
    for _ in range(100):
        page = await repository.list_page(workspace_id, sort, NO_FILTERS, (), after, size)
        walked += page
        if len(page) < size:
            return walked
        after = _cursor(page[-1], sort)
    raise AssertionError("The list never ends")


def _titles(recipes: Sequence[RecipeSummaryDTO]) -> list[str]:
    return [recipe.title for recipe in recipes]


async def test_newest_recipes_come_first(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    for title, minutes_ago in (("средний", 5), ("новый", 1), ("старый", 9)):
        await _add(session, workspace_id, title, created_at=START - timedelta(minutes=minutes_ago))

    walked = await _walk(session, workspace_id, RecipeSort.NEWEST, 1)

    assert _titles(walked) == ["новый", "средний", "старый"]


async def test_titles_are_in_russian_order_without_regard_to_case(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    for title in ("Caesar", "Яблоко", "ёжик", "Борщ", "ежевика", "Еда", "борщ", "Ежи"):
        await _add(session, workspace_id, title)

    walked = await _walk(session, workspace_id, RecipeSort.TITLE, 2)

    assert _titles(walked) == [
        "борщ",
        "Борщ",
        "Еда",
        "ежевика",
        "Ежи",
        "ёжик",
        "Яблоко",
        "Caesar",
    ]


async def test_quickest_come_first_and_unknown_time_last(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    for minutes in (None, 1440, 5, None, 30, None, 5):
        await _add(session, workspace_id, minutes=minutes)

    walked = await _walk(session, workspace_id, RecipeSort.ACTIVE_TIME, 2)

    assert [recipe.active_time_minutes for recipe in walked] == [5, 5, 30, 1440, None, None, None]
    assert len({recipe.id for recipe in walked}) == 7


@pytest.mark.parametrize("size", [1, 2, 3])
@pytest.mark.parametrize("sort", list(RecipeSort))
async def test_recipes_with_equal_keys_are_each_listed_once(
    session: AsyncSession, sort: RecipeSort, size: int
) -> None:
    workspace_id = await _workspace(session)
    added = [await _add(session, workspace_id, minutes=15) for _ in range(7)]

    walked = await _walk(session, workspace_id, sort, size)

    assert len(walked) == 7
    assert {recipe.id for recipe in walked} == set(added)


@pytest.mark.parametrize("sort", list(RecipeSort))
async def test_recipes_of_a_neighbour_are_on_no_page(
    session: AsyncSession, sort: RecipeSort
) -> None:
    mine, theirs = await _workspace(session), await _workspace(session)
    own = {await _add(session, mine, minutes=number + 1) for number in range(3)}
    for number in range(3):
        await _add(session, theirs, minutes=number + 1)

    walked = await _walk(session, mine, sort, 1)

    assert {recipe.id for recipe in walked} == own


async def test_every_recipe_has_its_own_tags_in_order_of_id(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    first = await _add(session, workspace_id, "А")
    await _add(session, workspace_id, "Б")
    third = await _add(session, workspace_id, "В")
    tags = [
        Tag(id=uuid.uuid4(), workspace_id=workspace_id, name=name, search_name=search_key(name))
        for name in ("обед", "ужин", "завтрак")
    ]
    session.add_all(tags)
    await session.flush()
    ids = sorted((tag.id for tag in tags), reverse=True)
    session.add_all([RecipeTag(recipe_id=first, tag_id=tag_id) for tag_id in ids])
    session.add(RecipeTag(recipe_id=third, tag_id=ids[0]))
    await session.flush()

    page = await SqlRecipeRepository(session).list_page(
        workspace_id, RecipeSort.TITLE, NO_FILTERS, (), None, 10
    )

    assert [recipe.tag_ids for recipe in page] == [tuple(sorted(ids)), (), (ids[0],)]


@pytest.mark.parametrize(("count", "queries"), [(0, 1), (1, 2), (30, 2)])
async def test_page_is_read_in_two_queries(session: AsyncSession, count: int, queries: int) -> None:
    workspace_id = await _workspace(session)
    for _ in range(count):
        await _add(session, workspace_id)
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    event.listen(session.bind.sync_engine, "before_cursor_execute", record)

    page = await SqlRecipeRepository(session).list_page(
        workspace_id, RecipeSort.NEWEST, NO_FILTERS, (), None, 50
    )

    assert len(page) == count
    assert len(statements) == queries


@pytest.mark.parametrize(
    ("sort", "key", "index"),
    [
        (RecipeSort.NEWEST, START, "recipes_workspace_id_created_at_id_idx"),
        (RecipeSort.TITLE, "Рецепт 5", "recipes_workspace_id_title_id_idx"),
        (RecipeSort.ACTIVE_TIME, 30, "recipes_workspace_id_time_key_id_idx"),
        (RecipeSort.ACTIVE_TIME, None, "recipes_workspace_id_time_key_id_idx"),
    ],
)
async def test_page_is_read_from_the_index_of_its_sort_even_in_a_generic_plan(
    session: AsyncSession, sort: RecipeSort, key: datetime | str | int | None, index: str
) -> None:
    workspace_id = await _workspace(session)
    await session.execute(
        text(
            "INSERT INTO recipes (id, workspace_id, title, search_title, instructions,"
            " active_time_minutes, created_at)"
            " SELECT gen_random_uuid(), :workspace, 'Рецепт ' || n, ' рецепт ' || n, '',"
            " CASE WHEN n % 4 > 0 THEN n % 200 + 1 END, now() - n * interval '1 minute'"
            " FROM generate_series(1, 2000) n"
        ),
        {"workspace": workspace_id},
    )
    await session.execute(text("ANALYZE recipes"))
    for setting in (
        "LOAD 'auto_explain'",
        "SET LOCAL auto_explain.log_min_duration = 0",
        "SET LOCAL client_min_messages = log",
        "SET LOCAL plan_cache_mode = force_generic_plan",
    ):
        await session.execute(text(setting))
    driver: Any = (await (await session.connection()).get_raw_connection()).driver_connection
    plans: list[str] = []

    def record(_: Any, message: Any) -> None:
        plans.append(message.message)

    driver.add_log_listener(record)
    await SqlRecipeRepository(session).list_page(
        workspace_id, sort, NO_FILTERS, (), RecipeCursorDTO(key=key, id=uuid.uuid4()), 21
    )
    await session.execute(text("SELECT 1"))
    driver.remove_log_listener(record)

    plan = next(plan for plan in plans if "ORDER BY" in plan and "recipe_tags" not in plan)
    assert f"using {index} on recipes" in plan
    assert "ROW(" in plan.split("Index Cond:")[1].splitlines()[0]
    assert "Sort Key" not in plan
