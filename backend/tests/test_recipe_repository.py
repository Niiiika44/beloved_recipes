import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.text import search_key
from app.modules.catalog.domain.enums import ImageStatus, RecipeSort, Unit
from app.modules.catalog.infrastructure.models import (
    Image,
    Ingredient,
    Recipe,
    RecipeIngredient,
    RecipeTag,
    Tag,
)
from app.modules.catalog.infrastructure.repositories.ingredients import SqlIngredientRepository
from app.modules.catalog.infrastructure.repositories.recipes import SqlRecipeRepository
from app.modules.catalog.infrastructure.repositories.tags import SqlTagRepository
from app.modules.catalog.service.dto import (
    ImageDTO,
    RecipeFiltersDTO,
    RecipeInputDTO,
    RecipeLineInputDTO,
)
from app.modules.identity.infrastructure.models import User, Workspace

KEY = " рамен"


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


async def _user(session: AsyncSession) -> uuid.UUID:
    user = User(email=f"{uuid.uuid4().hex}@example.com", display_name="Cook")
    session.add(user)
    await session.flush()
    return user.id


async def _local(session: AsyncSession, workspace_id: uuid.UUID, name: str) -> uuid.UUID:
    ingredient = Ingredient(name=name, search_name=search_key(name), workspace_id=workspace_id)
    session.add(ingredient)
    await session.flush()
    return ingredient.id


async def _shared(session: AsyncSession, name: str) -> uuid.UUID:
    found = await session.scalar(select(Ingredient.id).where(Ingredient.search_name == name))
    assert found is not None
    return found


def _recipe(*lines: tuple[uuid.UUID, str | None, Unit, str | None]) -> RecipeInputDTO:
    return RecipeInputDTO(
        title="Рамен",
        instructions="Сварить",
        active_time_minutes=15,
        ingredients=tuple(
            RecipeLineInputDTO(ingredient, None if amount is None else Decimal(amount), unit, note)
            for ingredient, amount, unit, note in lines
        ),
    )


def _statements(session: AsyncSession) -> list[str]:
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    event.listen(session.bind.sync_engine, "before_cursor_execute", record)
    return statements


async def test_created_recipe_is_what_is_read_back(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    kimchi = await _local(session, workspace_id, "Кимчи")
    salt = await _shared(session, "соль")
    repository = SqlRecipeRepository(session)

    created = await repository.create(
        workspace_id,
        await _user(session),
        _recipe(
            (kimchi, "0.1", Unit.KG, "острое"),
            (salt, None, Unit.TO_TASTE, None),
            (kimchi, "50", Unit.G, "сверху"),
        ),
        KEY,
    )

    assert await repository.get(workspace_id, created.id) == created
    assert (created.title, created.instructions, created.active_time_minutes) == (
        "Рамен",
        "Сварить",
        15,
    )
    assert [
        (line.ingredient.name, line.ingredient.is_local, line.amount, line.unit, line.note)
        for line in created.ingredients
    ] == [
        ("Кимчи", True, Decimal("0.100"), Unit.KG, "острое"),
        ("Соль", False, None, Unit.TO_TASTE, None),
        ("Кимчи", True, Decimal("50.000"), Unit.G, "сверху"),
    ]
    assert str(created.ingredients[0].amount) == "0.100"


async def test_lines_keep_the_order_they_were_written_in(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    names = ["Яблоко", "Абрикос", "Морковь", "Банан"]
    ids = [await _local(session, workspace_id, name) for name in names]

    created = await SqlRecipeRepository(session).create(
        workspace_id, await _user(session), _recipe(*[(i, "1", Unit.PIECE, None) for i in ids]), KEY
    )
    await session.execute(
        update(RecipeIngredient)
        .where(RecipeIngredient.recipe_id == created.id, RecipeIngredient.position == 0)
        .values(note="первым")
    )
    found = await SqlRecipeRepository(session).get(workspace_id, created.id)

    assert found is not None
    assert [line.ingredient.name for line in found.ingredients] == names


async def test_recipe_without_ingredients_is_found(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    repository = SqlRecipeRepository(session)

    created = await repository.create(workspace_id, await _user(session), _recipe(), KEY)

    assert created.ingredients == ()
    assert await repository.get(workspace_id, created.id) == created


async def test_card_shows_the_current_ingredient_name(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    kimchi = await _local(session, workspace_id, "Кимчи")
    repository = SqlRecipeRepository(session)
    created = await repository.create(
        workspace_id, await _user(session), _recipe((kimchi, "1", Unit.G, None)), KEY
    )

    await session.execute(update(Ingredient).where(Ingredient.id == kimchi).values(name="Капуста"))
    found = await repository.get(workspace_id, created.id)

    assert found is not None
    assert found.ingredients[0].ingredient.name == "Капуста"


async def test_recipe_is_found_only_in_its_workspace(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    other = await _workspace(session)
    repository = SqlRecipeRepository(session)
    created = await repository.create(workspace_id, await _user(session), _recipe(), KEY)

    assert await repository.get(other, created.id) is None
    assert await repository.get(workspace_id, uuid.uuid7()) is None


async def test_count_sees_only_its_workspace(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    other = await _workspace(session)
    author = await _user(session)
    repository = SqlRecipeRepository(session)
    for _ in range(3):
        await repository.create(workspace_id, author, _recipe(), KEY)
    await repository.create(other, author, _recipe(), KEY)

    assert await repository.count(workspace_id) == 3
    assert await repository.count(other) == 1
    assert await repository.count(await _workspace(session)) == 0


async def test_full_card_is_read_in_three_queries(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    kimchi = await _local(session, workspace_id, "Кимчи")
    repository = SqlRecipeRepository(session)
    created = await repository.create(
        workspace_id, await _user(session), _recipe(*[(kimchi, "1", Unit.G, None)] * 40), KEY
    )
    statements = _statements(session)

    found = await repository.get(workspace_id, created.id)

    assert found is not None
    assert len(found.ingredients) == 40
    assert len(statements) == 3


async def test_usable_ingredients_are_shared_and_own_ones(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    other = await _workspace(session)
    own = await _local(session, workspace_id, "Кимчи")
    foreign = await _local(session, other, "Кимчи")
    salt = await _shared(session, "соль")
    repository = SqlIngredientRepository(session)

    usable = await repository.find_usable(workspace_id, {own, foreign, salt, uuid.uuid7()})

    assert usable == {own, salt}
    assert await repository.find_usable(workspace_id, set()) == set()


async def test_ingredient_is_used_while_some_recipe_has_it(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    kimchi = await _local(session, workspace_id, "Кимчи")
    miso = await _local(session, workspace_id, "Мисо")
    ingredients = SqlIngredientRepository(session)
    await SqlRecipeRepository(session).create(
        workspace_id, await _user(session), _recipe((kimchi, "1", Unit.G, None)), KEY
    )

    assert await ingredients.is_used(kimchi)
    assert not await ingredients.is_used(miso)
    assert not await ingredients.is_used(uuid.uuid7())


async def test_replaced_recipe_has_only_the_new_fields_and_lines(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    kimchi = await _local(session, workspace_id, "Кимчи")
    salt = await _shared(session, "соль")
    repository = SqlRecipeRepository(session)
    created = await repository.create(
        workspace_id,
        await _user(session),
        _recipe(
            (kimchi, "1", Unit.G, "a"), (kimchi, "2", Unit.G, "b"), (salt, None, Unit.PINCH, None)
        ),
        KEY,
    )
    neighbour = await repository.create(
        workspace_id, await _user(session), _recipe((kimchi, "3", Unit.G, "соседний")), KEY
    )
    await session.execute(
        update(Recipe)
        .where(Recipe.id == created.id)
        .values(updated_at=datetime(2026, 1, 1, tzinfo=UTC))
    )
    wanted = RecipeInputDTO(
        title="Мисо-рамен",
        instructions="Тушить",
        active_time_minutes=None,
        ingredients=(RecipeLineInputDTO(salt, Decimal("5"), Unit.G, "крупная"),),
    )

    replaced = await repository.replace(created.id, wanted, KEY)

    assert await repository.get(workspace_id, created.id) == replaced
    assert await repository.get(workspace_id, neighbour.id) == neighbour
    assert (replaced.title, replaced.instructions, replaced.active_time_minutes) == (
        "Мисо-рамен",
        "Тушить",
        None,
    )
    assert [(line.ingredient.name, line.amount, line.note) for line in replaced.ingredients] == [
        ("Соль", Decimal("5.000"), "крупная")
    ]
    stamped = await session.scalar(select(Recipe.updated_at).where(Recipe.id == created.id))
    assert stamped is not None
    assert stamped > datetime(2026, 1, 1, tzinfo=UTC)


async def test_replaced_recipe_may_lose_all_lines(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    kimchi = await _local(session, workspace_id, "Кимчи")
    repository = SqlRecipeRepository(session)
    created = await repository.create(
        workspace_id, await _user(session), _recipe((kimchi, "1", Unit.G, None)), KEY
    )

    replaced = await repository.replace(created.id, _recipe(), KEY)

    assert replaced.ingredients == ()
    assert not await SqlIngredientRepository(session).is_used(kimchi)


async def test_deleted_recipe_takes_its_lines_and_frees_its_ingredients(
    session: AsyncSession,
) -> None:
    workspace_id = await _workspace(session)
    kimchi = await _local(session, workspace_id, "Кимчи")
    recipes = SqlRecipeRepository(session)
    created = await recipes.create(
        workspace_id, await _user(session), _recipe((kimchi, "1", Unit.G, None)), KEY
    )
    neighbour = await recipes.create(workspace_id, await _user(session), _recipe(), KEY)

    assert await recipes.delete(workspace_id, created.id)

    assert await recipes.get(workspace_id, created.id) is None
    assert await recipes.get(workspace_id, neighbour.id) == neighbour
    lines = await session.scalar(
        select(func.count())
        .select_from(RecipeIngredient)
        .where(RecipeIngredient.recipe_id == created.id)
    )
    assert lines == 0
    assert not await SqlIngredientRepository(session).is_used(kimchi)


async def test_recipe_is_deleted_only_from_its_workspace(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    recipes = SqlRecipeRepository(session)
    created = await recipes.create(workspace_id, await _user(session), _recipe(), KEY)

    assert not await recipes.delete(await _workspace(session), created.id)
    assert not await recipes.delete(workspace_id, uuid.uuid7())
    assert await recipes.get(workspace_id, created.id) == created


async def _tag_ids(session: AsyncSession, workspace_id: uuid.UUID, count: int) -> list[uuid.UUID]:
    tags = [
        Tag(id=uuid.uuid7(), name=f"тег {i}", search_name=f"тег {i}", workspace_id=workspace_id)
        for i in range(count)
    ]
    session.add_all(tags)
    await session.flush()
    return [tag.id for tag in tags]


def _tagged(*tag_ids: uuid.UUID) -> RecipeInputDTO:
    return RecipeInputDTO("Рамен", "Сварить", 15, (), tag_ids)


async def test_recipe_is_read_back_with_its_tags_in_order_of_id(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    first, second, third = await _tag_ids(session, workspace_id, 3)
    repository = SqlRecipeRepository(session)

    created = await repository.create(
        workspace_id, await _user(session), _tagged(third, first, second), KEY
    )

    assert created.tag_ids == (first, second, third)
    assert await repository.get(workspace_id, created.id) == created


async def test_replace_swaps_the_tags_of_one_recipe_only(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    first, second, third = await _tag_ids(session, workspace_id, 3)
    author = await _user(session)
    repository = SqlRecipeRepository(session)
    recipe = await repository.create(workspace_id, author, _tagged(first, second), KEY)
    neighbour = await repository.create(workspace_id, author, _tagged(first), KEY)

    swapped = await repository.replace(recipe.id, _tagged(second, third), KEY)
    stripped = await repository.replace(neighbour.id, _tagged(), KEY)

    assert swapped.tag_ids == (second, third)
    assert await repository.get(workspace_id, recipe.id) == swapped
    assert stripped.tag_ids == ()


async def test_deleted_tag_leaves_its_recipes_otherwise_untouched(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    first, second = await _tag_ids(session, workspace_id, 2)
    repository = SqlRecipeRepository(session)
    recipe = await repository.create(
        workspace_id, await _user(session), _tagged(first, second), KEY
    )
    long_ago = datetime(2026, 1, 1, tzinfo=UTC)
    await session.execute(update(Recipe).where(Recipe.id == recipe.id).values(updated_at=long_ago))

    assert await SqlTagRepository(session).delete(workspace_id, first)

    found = await repository.get(workspace_id, recipe.id)
    assert found is not None
    assert (found.title, found.tag_ids) == ("Рамен", (second,))
    stamped = await session.scalar(select(Recipe.updated_at).where(Recipe.id == recipe.id))
    assert stamped == long_ago


async def test_deleted_recipe_drops_its_links_but_not_the_tags(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    [tag_id] = await _tag_ids(session, workspace_id, 1)
    repository = SqlRecipeRepository(session)
    recipe = await repository.create(workspace_id, await _user(session), _tagged(tag_id), KEY)

    assert await repository.delete(workspace_id, recipe.id)

    assert await session.scalar(select(func.count()).select_from(RecipeTag)) == 0
    assert await SqlTagRepository(session).get(workspace_id, tag_id) is not None


async def test_search_title_is_written_on_creation_and_replacement(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    author = await _user(session)
    repository = SqlRecipeRepository(session)
    recipe = await repository.create(workspace_id, author, _recipe(), " рамен")
    neighbour = await repository.create(workspace_id, author, _recipe(), " сосед")

    async def written(recipe_id: uuid.UUID) -> str | None:
        found: str | None = await session.scalar(
            select(Recipe.search_title).where(Recipe.id == recipe_id)
        )
        return found

    created = await written(recipe.id)
    await repository.replace(recipe.id, _recipe(), " борщ")

    assert created == " рамен"
    assert await written(recipe.id) == " борщ"
    assert await written(neighbour.id) == " сосед"


async def test_recipe_is_read_with_its_image(session: AsyncSession) -> None:
    workspace_id, author = await _workspace(session), await _user(session)
    images = [
        Image(workspace_id=workspace_id, declared_bytes=9, status=status, width=30, height=20)
        for status in (ImageStatus.READY, ImageStatus.PENDING)
    ]
    session.add_all(images)
    await session.flush()
    first, second = (ImageDTO(image.id, image.status, 9, 30, 20) for image in images)
    repository = SqlRecipeRepository(session)

    created = await repository.create(
        workspace_id, author, replace(_recipe(), image_id=first.id), KEY
    )
    assert created.image == first
    assert await repository.get(workspace_id, created.id) == created

    replaced = await repository.replace(created.id, replace(_recipe(), image_id=second.id), KEY)
    assert replaced.image == second
    assert await repository.get(workspace_id, created.id) == replaced
    [listed] = await repository.list_page(
        workspace_id, RecipeSort.NEWEST, RecipeFiltersDTO((), (), (), None), (), None, 10
    )
    assert listed.image == second

    cleared = await repository.replace(created.id, _recipe(), KEY)
    assert cleared.image is None
    [listed] = await repository.list_page(
        workspace_id, RecipeSort.NEWEST, RecipeFiltersDTO((), (), (), None), (), None, 10
    )
    assert listed.image is None
