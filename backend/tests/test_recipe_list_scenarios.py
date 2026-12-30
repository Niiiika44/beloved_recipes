import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from catalog_fakes import FakeCatalogUnitOfWork, FakeImageUrls, FakeIngredients, FakeRecipes

from app.modules.catalog.domain.enums import ImageStatus, RecipeSort
from app.modules.catalog.service.dto import (
    ImageDTO,
    ImageUrlsDTO,
    RecipeCursorDTO,
    RecipeFiltersDTO,
    RecipePageDTO,
    RecipeSummaryDTO,
)
from app.modules.catalog.service.recipes import list_recipes
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.service.dto import WorkspaceAccessDTO

ACCESS = WorkspaceAccessDTO(
    workspace_id=uuid.uuid7(), user_id=uuid.uuid7(), role=WorkspaceRole.MEMBER
)
NO_FILTERS = RecipeFiltersDTO((), (), (), None)
START = datetime(2026, 12, 24, tzinfo=UTC)


def _summaries(count: int) -> list[RecipeSummaryDTO]:
    return [
        RecipeSummaryDTO(
            id=uuid.uuid7(),
            title=f"Рецепт {number}",
            active_time_minutes=number + 1,
            tag_ids=(),
            created_at=START - timedelta(minutes=number),
        )
        for number in range(count)
    ]


async def _list(
    recipes: FakeRecipes,
    sort: RecipeSort = RecipeSort.NEWEST,
    after: RecipeCursorDTO | None = None,
    limit: int = 2,
    filters: RecipeFiltersDTO = NO_FILTERS,
    title: str = "",
) -> RecipePageDTO:
    uow = FakeCatalogUnitOfWork(recipes.ingredients, recipes=recipes)
    return await list_recipes(ACCESS, sort, filters, title, after, limit, uow, FakeImageUrls())


@pytest.fixture
def recipes() -> FakeRecipes:
    return FakeRecipes(FakeIngredients())


@pytest.mark.parametrize("count", [0, 1, 2])
async def test_page_that_holds_everything_has_no_next_one(recipes: FakeRecipes, count: int) -> None:
    recipes.summaries = _summaries(count)

    page = await _list(recipes)

    assert page == RecipePageDTO(items=tuple(recipes.summaries), next_cursor=None)


@pytest.mark.parametrize("sort", list(RecipeSort))
async def test_next_page_starts_after_the_last_shown_recipe(
    recipes: FakeRecipes, sort: RecipeSort
) -> None:
    recipes.summaries = _summaries(3)
    last = recipes.summaries[1]
    keys: dict[RecipeSort, datetime | str | int | None] = {
        RecipeSort.NEWEST: last.created_at,
        RecipeSort.TITLE: last.title,
        RecipeSort.ACTIVE_TIME: last.active_time_minutes,
    }

    page = await _list(recipes, sort)

    assert page.items == tuple(recipes.summaries[:2])
    assert page.next_cursor == RecipeCursorDTO(key=keys[sort], id=last.id)


async def test_page_is_asked_for_the_workspace_sort_and_cursor(recipes: FakeRecipes) -> None:
    after = RecipeCursorDTO(key="Борщ", id=uuid.uuid7())

    await _list(recipes, RecipeSort.TITLE, after, limit=5)

    assert recipes.asked == [(ACCESS.workspace_id, RecipeSort.TITLE, NO_FILTERS, (), after, 6)]


async def test_repeated_filters_are_collapsed_and_the_title_is_split_into_words(
    recipes: FakeRecipes,
) -> None:
    tag, ingredient, category = uuid.uuid7(), uuid.uuid7(), uuid.uuid7()
    filters = RecipeFiltersDTO((tag, tag), (ingredient, ingredient), (category, category), 30)

    await _list(recipes, filters=filters, title="  Ёжики «по-домаш")

    assert recipes.asked == [
        (
            ACCESS.workspace_id,
            RecipeSort.NEWEST,
            RecipeFiltersDTO((tag,), (ingredient,), (category,), 30),
            ("ежики", "по", "домаш"),
            None,
            3,
        )
    ]


@pytest.mark.parametrize("title", ["", "   "])
async def test_blank_title_does_not_filter(recipes: FakeRecipes, title: str) -> None:
    recipes.summaries = _summaries(1)

    page = await _list(recipes, title=title)

    assert page.items == tuple(recipes.summaries)


@pytest.mark.parametrize("title", ["%", "🍲", "\x00", "«»"])
async def test_title_without_a_single_word_finds_nothing_and_asks_nothing(
    recipes: FakeRecipes, title: str
) -> None:
    recipes.summaries = _summaries(1)

    page = await _list(recipes, title=title)

    assert page == RecipePageDTO(items=(), next_cursor=None)
    assert recipes.asked == []


async def test_ready_images_of_the_page_get_their_addresses(recipes: FakeRecipes) -> None:
    ready = ImageDTO(uuid.uuid7(), ImageStatus.READY, 1)
    pending = ImageDTO(uuid.uuid7(), ImageStatus.PENDING, 1)
    first, second, third = _summaries(3)
    recipes.summaries = [replace(first, image=ready), replace(second, image=pending), third]

    page = await _list(recipes, limit=3)

    urls = ImageUrlsDTO(small=f"small/{ready.id}", large=f"large/{ready.id}")
    assert [item.image for item in page.items] == [replace(ready, urls=urls), pending, None]
