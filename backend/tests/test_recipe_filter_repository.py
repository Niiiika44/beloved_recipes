import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.text import search_key
from app.modules.catalog.domain.enums import RecipeSort, Unit
from app.modules.catalog.domain.recipes import title_key, title_words
from app.modules.catalog.infrastructure.models import (
    Ingredient,
    IngredientCategory,
    Recipe,
    RecipeIngredient,
    RecipeTag,
    Tag,
)
from app.modules.catalog.infrastructure.repositories.recipes import SqlRecipeRepository
from app.modules.catalog.service.dto import RecipeCursorDTO, RecipeFiltersDTO
from app.modules.identity.infrastructure.models import Workspace


class Pantry:
    def __init__(self, session: AsyncSession, workspace_id: uuid.UUID) -> None:
        self.session = session
        self.workspace_id = workspace_id

    async def category(self, name: str, parent: uuid.UUID | None = None) -> uuid.UUID:
        category = IngredientCategory(id=uuid.uuid4(), name=name, parent_id=parent)
        self.session.add(category)
        await self.session.flush()
        return category.id

    async def ingredient(self, name: str, category: uuid.UUID | None = None) -> uuid.UUID:
        ingredient = Ingredient(
            id=uuid.uuid4(),
            name=name,
            search_name=search_key(name),
            workspace_id=self.workspace_id,
            category_id=category,
        )
        self.session.add(ingredient)
        await self.session.flush()
        return ingredient.id

    async def tag(self, name: str) -> uuid.UUID:
        tag = Tag(
            id=uuid.uuid4(),
            name=name,
            search_name=search_key(name),
            workspace_id=self.workspace_id,
        )
        self.session.add(tag)
        await self.session.flush()
        return tag.id

    async def recipe(
        self,
        title: str,
        *ingredients: uuid.UUID,
        tags: tuple[uuid.UUID, ...] = (),
        minutes: int | None = None,
    ) -> uuid.UUID:
        recipe = Recipe(
            id=uuid.uuid4(),
            workspace_id=self.workspace_id,
            title=title,
            search_title=title_key(title),
            instructions="",
            active_time_minutes=minutes,
            created_at=datetime(2026, 12, 24, tzinfo=UTC),
        )
        self.session.add(recipe)
        await self.session.flush()
        self.session.add_all(
            RecipeIngredient(
                recipe_id=recipe.id,
                position=position,
                ingredient_id=ingredient,
                amount=Decimal(1),
                unit=Unit.G,
            )
            for position, ingredient in enumerate(ingredients)
        )
        self.session.add_all(RecipeTag(recipe_id=recipe.id, tag_id=tag) for tag in tags)
        await self.session.flush()
        return recipe.id

    async def find(
        self,
        q: str = "",
        *,
        tags: tuple[uuid.UUID, ...] = (),
        ingredients: tuple[uuid.UUID, ...] = (),
        categories: tuple[uuid.UUID, ...] = (),
        minutes: int | None = None,
    ) -> list[str]:
        found = await SqlRecipeRepository(self.session).list_page(
            self.workspace_id,
            RecipeSort.TITLE,
            RecipeFiltersDTO(tags, ingredients, categories, minutes),
            title_words(q),
            None,
            100,
        )
        return [recipe.title for recipe in found]


async def _pantry(session: AsyncSession) -> Pantry:
    workspace = Workspace(name="Дом")
    session.add(workspace)
    await session.flush()
    return Pantry(session, workspace.id)


@pytest.fixture
async def session(migrated_schema: None) -> AsyncIterator[AsyncSession]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    async with get_session_factory()() as opened:
        yield opened
        await opened.rollback()

    await dispose_engine()


@pytest.fixture
async def pantry(session: AsyncSession) -> Pantry:
    return await _pantry(session)


async def test_recipe_must_have_every_tag(pantry: Pantry) -> None:
    breakfast, quick = await pantry.tag("Завтрак"), await pantry.tag("Быстро")
    await pantry.recipe("Омлет", tags=(breakfast, quick))
    await pantry.recipe("Сырники", tags=(breakfast,))
    await pantry.recipe("Борщ")

    assert await pantry.find(tags=(breakfast,)) == ["Омлет", "Сырники"]
    assert await pantry.find(tags=(breakfast, quick)) == ["Омлет"]
    assert await pantry.find(tags=(breakfast, uuid.uuid4())) == []


async def test_recipe_must_have_every_ingredient(pantry: Pantry) -> None:
    potato, onion = await pantry.ingredient("Картофан"), await pantry.ingredient("Лучок")
    await pantry.recipe("Драники", potato, onion)
    await pantry.recipe("Пюре", potato)
    await pantry.recipe("Суп", onion)

    assert await pantry.find(ingredients=(potato,)) == ["Драники", "Пюре"]
    assert await pantry.find(ingredients=(potato, onion)) == ["Драники"]


async def test_ingredient_on_two_lines_counts_once(pantry: Pantry) -> None:
    sugar, flour = await pantry.ingredient("Сахарок"), await pantry.ingredient("Мучица")
    await pantry.recipe("Торт", sugar, flour, sugar)
    await pantry.recipe("Сироп", sugar, sugar)

    assert await pantry.find(ingredients=(sugar,)) == ["Сироп", "Торт"]
    assert await pantry.find(ingredients=(sugar, flour)) == ["Торт"]


async def test_category_includes_its_subcategories(pantry: Pantry) -> None:
    meat = await pantry.category("Мясное")
    pork, beef = await pantry.category("Свиное", meat), await pantry.category("Говяжье", meat)
    neck = await pantry.ingredient("Шейка", pork)
    steak = await pantry.ingredient("Стейк", beef)
    bones = await pantry.ingredient("Кости", meat)
    await pantry.recipe("Буженина", neck)
    await pantry.recipe("Жаркое", neck, steak)
    await pantry.recipe("Холодец", bones)
    await pantry.recipe("Каша", await pantry.ingredient("Крупа"))

    assert await pantry.find(categories=(meat,)) == ["Буженина", "Жаркое", "Холодец"]
    assert await pantry.find(categories=(pork,)) == ["Буженина", "Жаркое"]
    assert await pantry.find(categories=(pork, beef)) == ["Жаркое"]
    assert await pantry.find(categories=(meat, pork)) == ["Буженина", "Жаркое"]
    assert await pantry.find(categories=(uuid.uuid4(),)) == []


async def test_recipe_must_have_something_from_every_category(pantry: Pantry) -> None:
    meat, mushrooms = await pantry.category("Мясное"), await pantry.category("Грибное")
    steak = await pantry.ingredient("Стейк", meat)
    mince = await pantry.ingredient("Фаршик", meat)
    champignon = await pantry.ingredient("Шампик", mushrooms)
    await pantry.recipe("Бефстроганов", steak, champignon)
    await pantry.recipe("Котлеты", steak, mince)

    assert await pantry.find(categories=(meat, mushrooms)) == ["Бефстроганов"]


async def test_time_limit_is_inclusive_and_hides_unknown_time(pantry: Pantry) -> None:
    await pantry.recipe("Чай", minutes=5)
    await pantry.recipe("Омлет", minutes=15)
    await pantry.recipe("Борщ", minutes=16)
    await pantry.recipe("Холодец")

    assert await pantry.find(minutes=15) == ["Омлет", "Чай"]
    assert await pantry.find(minutes=1440) == ["Борщ", "Омлет", "Чай"]


@pytest.mark.parametrize(
    ("q", "titles"),
    [
        ("оливье", ["Салат «Оливье»"]),
        ("ОЛИВ", ["Салат «Оливье»"]),
        ("оливье салат", ["Салат «Оливье»"]),
        ("салат", ["Салат «Оливье»", "Салат из фасоли"]),
        ("салат борщ", []),
        ("ежик", ["Ёжики по-домашнему"]),
        ("ДОМАШН", ["Ёжики по-домашнему"]),
        ("соль", ["Соль с травами"]),
        ("вье", []),
        ("a_b", ["a_b"]),
        ("a%", ["a_b", "axb"]),
    ],
)
async def test_every_word_is_searched_from_the_start_of_a_word(
    pantry: Pantry, q: str, titles: list[str]
) -> None:
    for title in (
        "Салат «Оливье»",
        "Салат из фасоли",
        "Ёжики по-домашнему",
        "Соль с травами",
        "a_b",
        "axb",
    ):
        await pantry.recipe(title)

    assert sorted(await pantry.find(q)) == sorted(titles)


async def test_all_filters_apply_together(pantry: Pantry) -> None:
    meat = await pantry.category("Мясное")
    potato = await pantry.ingredient("Картофан")
    steak = await pantry.ingredient("Стейк", meat)
    dinner = await pantry.tag("Ужин")
    await pantry.recipe("Рагу домашнее", potato, steak, tags=(dinner,), minutes=30)
    await pantry.recipe("Жаркое домашнее", potato, steak, tags=(dinner,), minutes=30)
    await pantry.recipe("Рагу без тега", potato, steak, minutes=30)
    await pantry.recipe("Рагу без мяса", potato, tags=(dinner,), minutes=30)
    await pantry.recipe("Рагу без картошки", steak, tags=(dinner,), minutes=30)
    await pantry.recipe("Рагу долгое", potato, steak, tags=(dinner,), minutes=90)

    found = await pantry.find(
        "рагу", tags=(dinner,), ingredients=(potato,), categories=(meat,), minutes=60
    )

    assert found == ["Рагу домашнее"]


async def test_filters_never_reach_a_neighbour(session: AsyncSession, pantry: Pantry) -> None:
    neighbour = await _pantry(session)
    category = await pantry.category("Мясное")
    theirs = await neighbour.ingredient("Стейк", category)
    tag = await neighbour.tag("Ужин")
    await neighbour.recipe("Рагу", theirs, tags=(tag,), minutes=5)
    await pantry.recipe("Чай")

    assert await pantry.find("рагу") == []
    assert await pantry.find(tags=(tag,)) == []
    assert await pantry.find(ingredients=(theirs,)) == []
    assert await pantry.find(categories=(category,)) == []
    assert await pantry.find(minutes=60) == []


async def test_filtered_list_goes_on_from_its_cursor(pantry: Pantry) -> None:
    tag = await pantry.tag("Ужин")
    for number in range(9):
        await pantry.recipe(f"Рагу {number}", tags=(tag,) if number % 2 == 0 else ())
    repository = SqlRecipeRepository(pantry.session)
    filters = RecipeFiltersDTO((tag,), (), (), None)
    titles: list[str] = []
    after = None

    for _ in range(3):
        page = await repository.list_page(
            pantry.workspace_id, RecipeSort.TITLE, filters, ("рагу",), after, 2
        )
        titles += [recipe.title for recipe in page]
        after = RecipeCursorDTO(key=page[-1].title, id=page[-1].id)

    assert titles == ["Рагу 0", "Рагу 2", "Рагу 4", "Рагу 6", "Рагу 8"]
