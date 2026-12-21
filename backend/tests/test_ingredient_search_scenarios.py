import uuid
from collections.abc import Sequence
from itertools import permutations

import pytest
from catalog_fakes import FakeCatalogUnitOfWork, FakeIngredients

from app.modules.catalog.service.dto import IngredientDTO, IngredientMatchDTO
from app.modules.catalog.service.ingredients import search_ingredients
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.service.dto import WorkspaceAccessDTO

ACCESS = WorkspaceAccessDTO(
    workspace_id=uuid.uuid7(), user_id=uuid.uuid7(), role=WorkspaceRole.MEMBER
)


def _ingredient(name: str, is_local: bool = False) -> IngredientDTO:
    return IngredientDTO(
        id=uuid.uuid7(), name=name, category_id=None, default_unit=None, is_local=is_local
    )


def _match(ingredient: IngredientDTO, alias: str | None = None) -> IngredientMatchDTO:
    return IngredientMatchDTO(ingredient=ingredient, matched_alias=alias)


async def _search(
    query: str, matches: Sequence[IngredientMatchDTO], limit: int = 10
) -> list[IngredientMatchDTO]:
    uow = FakeCatalogUnitOfWork(FakeIngredients(matches))
    found = await search_ingredients(ACCESS, query, uow, limit)
    assert uow.commits == 0
    return found


async def test_better_matches_come_first_whatever_the_storage_order() -> None:
    expected = [
        _match(_ingredient("Перец")),
        _match(_ingredient("Перец чили")),
        _match(_ingredient("Паприка"), "перец сладкий"),
        _match(_ingredient("Молотый перец")),
    ]

    for stored in permutations(expected):
        assert await _search("перец", stored) == expected


async def test_ingredient_found_twice_is_shown_once_by_its_best_match() -> None:
    onion = _ingredient("Лук репчатый")
    green = _ingredient("Лук зелёный")

    found = await _search("лук", [_match(green), _match(onion), _match(onion, "лук")])

    assert found == [_match(onion, "лук"), _match(green)]


async def test_alias_is_hidden_when_the_name_matches_as_well() -> None:
    potato = _ingredient("Картофель")

    found = await _search("кар", [_match(potato, "картошка"), _match(potato)])

    assert found == [_match(potato)]


async def test_own_ingredients_go_before_shared_ones_of_the_same_rank() -> None:
    shared = _ingredient("Сыр адыгейский")
    own = _ingredient("Сыр домашний", is_local=True)

    found = await _search("сыр", [_match(shared), _match(own)])

    assert found == [_match(own), _match(shared)]


async def test_shared_exact_match_goes_before_own_partial_ones() -> None:
    shared = _ingredient("Соль")
    own = _ingredient("Соль морская", is_local=True)

    found = await _search("соль", [_match(own), _match(shared)])

    assert found == [_match(shared), _match(own)]


async def test_equal_matches_go_by_the_alphabet_ignoring_case_and_yo() -> None:
    names = ["Перец белый", "перец ёлочный", "Перец жгучий"]
    matches = [_match(_ingredient(name)) for name in names]

    found = await _search("перец", list(reversed(matches)))

    assert [match.ingredient.name for match in found] == names


async def test_limit_counts_ingredients_and_not_matches() -> None:
    first = _ingredient("Томат")
    second = _ingredient("Томатная паста")
    third = _ingredient("Томатный соус")

    found = await _search(
        "томат",
        [_match(first), _match(first, "томаты"), _match(second), _match(third)],
        limit=2,
    )

    assert found == [_match(first), _match(second)]


async def test_storage_is_asked_for_the_key_in_the_checked_workspace() -> None:
    ingredients = FakeIngredients()

    await search_ingredients(ACCESS, "  МЁД  липовый ", FakeCatalogUnitOfWork(ingredients), 5)

    assert ingredients.searches == [(ACCESS.workspace_id, "мед липовый", 5)]


@pytest.mark.parametrize(
    "query", ["", "  \t ", "кар\x00", "кар‮"], ids=["empty", "blank", "nul", "bidi"]
)
async def test_query_that_cannot_match_does_not_reach_the_storage(query: str) -> None:
    ingredients = FakeIngredients([_match(_ingredient("Картофель"))])

    found = await search_ingredients(ACCESS, query, FakeCatalogUnitOfWork(ingredients), 10)

    assert found == []
    assert ingredients.searches == []


async def test_joined_emoji_can_be_searched() -> None:
    cook = "\U0001f469‍\U0001f373"
    dish = _ingredient(f"{cook} рагу", is_local=True)

    assert await _search(cook, [_match(dish)]) == [_match(dish)]
