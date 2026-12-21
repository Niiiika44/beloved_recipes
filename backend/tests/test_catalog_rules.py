from typing import Any, cast, get_args

import pytest

from app.core.text import LineProblem, search_key
from app.modules.catalog.domain.enums import Dimension, MatchRank, Unit
from app.modules.catalog.domain.exceptions import InvalidIngredientNameError
from app.modules.catalog.domain.ingredients import (
    INGREDIENT_NAME_MAX_LENGTH,
    match_rank,
    normalize_ingredient_name,
)
from app.modules.catalog.domain.units import UNIT_DIMENSION


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        ("Картофель", "картофель"),
        ("Мёд", "мед"),
        ("ЁЛКА", "елка"),
        ("Ёлка", "елка"),
        ("йогурт", "йогурт"),
        ("Ｍｉｌｋ", "milk"),
        ("Straße", "strasse"),
        ("  Рис ", "рис"),
        ("Соевый   соус", "соевый соус"),
        ("Соевый соус", "соевый соус"),
        ("Соевый\tсоус", "соевый соус"),
        ("Лук-порей", "лук-порей"),
        (" \t ", ""),
    ],
    ids=[
        "case",
        "yo",
        "capital_yo",
        "decomposed_yo",
        "decomposed_short_i",
        "full_width",
        "casefold_not_lower",
        "outer_spaces",
        "inner_spaces",
        "no_break_space",
        "tab",
        "hyphen_is_kept",
        "blank",
    ],
)
def test_search_key_hides_differences_people_do_not_notice(raw: str, key: str) -> None:
    assert search_key(raw) == key


@pytest.mark.parametrize("raw", ["Мёд", "ЁЛКА", "Ｍｉｌｋ  Straße", "Соевый   соус"])
def test_search_key_of_a_key_is_the_same_key(raw: str) -> None:
    assert search_key(search_key(raw)) == search_key(raw)


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("  Сыр твёрдый ", "Сыр твёрдый"),
        ("Ёжик", "Ёжик"),
        ("я" * INGREDIENT_NAME_MAX_LENGTH, "я" * INGREDIENT_NAME_MAX_LENGTH),
        (f" {'я' * INGREDIENT_NAME_MAX_LENGTH} ", "я" * INGREDIENT_NAME_MAX_LENGTH),
        ("Сливки 33½ %", "Сливки 33½ %"),
    ],
    ids=["spaces", "decomposed", "at_limit", "at_limit_after_trim", "fraction"],
)
def test_ingredient_name_keeps_what_the_user_meant(raw: str, name: str) -> None:
    assert normalize_ingredient_name(raw) == name


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("", "empty"),
        ("  \t ", "empty"),
        ("я" * (INGREDIENT_NAME_MAX_LENGTH + 1), "too_long"),
        ("Соль\nСахар", "bad_characters"),
        ("Соль‮рахаС", "bad_characters"),
    ],
    ids=["empty", "blank", "over_limit", "line_break", "bidi_override"],
)
def test_bad_ingredient_name_is_refused_with_its_reason(raw: str, reason: str) -> None:
    with pytest.raises(InvalidIngredientNameError) as caught:
        normalize_ingredient_name(raw)

    assert caught.value.reason == reason
    assert caught.value.code == "ingredient_name_invalid"
    assert caught.value.field == "name"


def test_ingredient_name_limit_is_a_hundred_characters() -> None:
    assert INGREDIENT_NAME_MAX_LENGTH == 100


def test_every_name_problem_has_its_own_message() -> None:
    problems = set(get_args(LineProblem))

    assert set(InvalidIngredientNameError.messages) == problems
    assert len(set(InvalidIngredientNameError.messages.values())) == len(problems)


def test_every_unit_has_its_dimension() -> None:
    assert dict(UNIT_DIMENSION) == {
        Unit.G: Dimension.MASS,
        Unit.KG: Dimension.MASS,
        Unit.ML: Dimension.VOLUME,
        Unit.L: Dimension.VOLUME,
        Unit.TSP: Dimension.VOLUME,
        Unit.TBSP: Dimension.VOLUME,
        Unit.PIECE: Dimension.COUNT,
        Unit.PINCH: Dimension.UNMEASURED,
        Unit.TO_TASTE: Dimension.UNMEASURED,
    }
    assert set(UNIT_DIMENSION) == set(Unit)


def test_unit_dimensions_cannot_be_changed_at_runtime() -> None:
    dimensions = cast(Any, UNIT_DIMENSION)

    with pytest.raises(TypeError):
        dimensions[Unit.PINCH] = Dimension.MASS


@pytest.mark.parametrize(
    ("key", "search_name", "alias_key", "rank"),
    [
        ("соль", "соль", None, MatchRank.EXACT),
        ("лук", "лук репчатый", "лук", MatchRank.EXACT),
        ("лук", "лук зеленый", None, MatchRank.NAME_START),
        ("кар", "картофель", "картошка", MatchRank.NAME_START),
        ("картош", "картофель", "картошка", MatchRank.ALIAS_START),
        ("соус", "соевый соус", None, MatchRank.WORD_START),
        ("поре", "лук-порей", None, MatchRank.WORD_START),
        ("груд", "куриное филе", "куриная грудка", MatchRank.WORD_START),
    ],
    ids=[
        "exact_name",
        "exact_alias",
        "name_start",
        "name_start_wins_over_alias_start",
        "alias_start",
        "word_after_space",
        "word_after_hyphen",
        "word_of_alias",
    ],
)
def test_match_is_ranked_by_how_it_was_found(
    key: str, search_name: str, alias_key: str | None, rank: MatchRank
) -> None:
    assert match_rank(key, search_name, alias_key) is rank


def test_better_matches_have_smaller_ranks() -> None:
    assert sorted(MatchRank) == [
        MatchRank.EXACT,
        MatchRank.NAME_START,
        MatchRank.ALIAS_START,
        MatchRank.WORD_START,
    ]
