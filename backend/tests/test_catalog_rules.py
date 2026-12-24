from decimal import Decimal
from typing import Any, cast, get_args

import pytest

from app.core.text import LineProblem, normalize_text, search_key
from app.modules.catalog.domain.enums import Dimension, MatchRank, Unit
from app.modules.catalog.domain.exceptions import (
    AmountProblem,
    InvalidActiveTimeError,
    InvalidAmountError,
    InvalidIngredientNameError,
    InvalidInstructionsError,
    InvalidNoteError,
    InvalidRecipeTitleError,
    InvalidTagNameError,
    TooManyIngredientsError,
    TooManyTagsError,
    UnknownIngredientError,
    UnknownTagError,
)
from app.modules.catalog.domain.ingredients import (
    INGREDIENT_NAME_MAX_LENGTH,
    match_rank,
    normalize_ingredient_name,
)
from app.modules.catalog.domain.recipes import (
    ACTIVE_TIME_MAX_MINUTES,
    INGREDIENT_NOTE_MAX_LENGTH,
    RECIPE_INGREDIENTS_MAX,
    RECIPE_INSTRUCTIONS_MAX_LENGTH,
    RECIPE_TAGS_MAX,
    RECIPE_TITLE_MAX_LENGTH,
    check_active_time,
    check_amount,
    check_ingredients_count,
    check_tags_count,
    normalize_instructions,
    normalize_note,
    normalize_recipe_title,
    title_key,
    title_words,
)
from app.modules.catalog.domain.tags import TAG_NAME_MAX_LENGTH, normalize_tag_name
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


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("Кар\u00adто\u00adфель", "Картофель"),
        ("Соль\u200b по вкусу", "Соль по вкусу"),
        ("\ufeffБорщ", "Борщ"),
        ("Шаг 1\vШаг 2\fШаг 3", "Шаг 1\nШаг 2\nШаг 3"),
        ("а\r\nб\rв", "а\nб\nв"),
        ("а\u2028б", "а\nб"),
        ("а\u2029б", "а\nб"),
        ("а\x85б", "а\nб"),
        ("а\tб", "а б"),
        ("а\x00б", "аб"),
        ("а\ud800б", "аб"),
        ("е\u00ad\u0308ж", "ёж"),
        ("👩\u200d🍳 и ½ ч. л.", "👩\u200d🍳 и ½ ч. л."),
        ("\n  Шаг 1\n\nШаг 2  \n", "Шаг 1\n\nШаг 2"),
        ("200\u00a0г", "200\u00a0г"),
    ],
    ids=[
        "soft_hyphens",
        "zero_width_space",
        "byte_order_mark",
        "word_line_breaks",
        "crlf_and_cr",
        "line_separator",
        "paragraph_separator",
        "next_line",
        "tab",
        "nul",
        "lone_surrogate",
        "composed_after_removal",
        "zwj_and_fraction_kept",
        "outer_blank_lines",
        "no_break_space_kept",
    ],
)
def test_text_loses_invisible_characters_but_keeps_what_is_seen(raw: str, text: str) -> None:
    assert normalize_text(raw) == text


def test_recipe_title_is_trimmed() -> None:
    assert normalize_recipe_title("  Борщ \n") == "Борщ"
    assert normalize_recipe_title("я" * RECIPE_TITLE_MAX_LENGTH) == "я" * RECIPE_TITLE_MAX_LENGTH


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (" \t", "empty"),
        ("я" * (RECIPE_TITLE_MAX_LENGTH + 1), "too_long"),
        ("Бо\u00adрщ", "bad_characters"),
    ],
    ids=["empty", "too_long", "invisible_character"],
)
def test_bad_recipe_title_names_its_problem(raw: str, reason: str) -> None:
    with pytest.raises(InvalidRecipeTitleError) as caught:
        normalize_recipe_title(raw)

    assert (caught.value.loc, caught.value.reason) == (("title",), reason)


def test_instructions_are_measured_after_cleaning() -> None:
    visible = "я" * RECIPE_INSTRUCTIONS_MAX_LENGTH

    assert normalize_instructions(visible + "\u00ad" * 10) == visible
    assert normalize_instructions("") == ""
    with pytest.raises(InvalidInstructionsError) as caught:
        normalize_instructions(visible + "я")
    assert (caught.value.loc, caught.value.reason) == (("instructions",), "too_long")


@pytest.mark.parametrize("minutes", [None, 1, ACTIVE_TIME_MAX_MINUTES])
def test_active_time_within_a_day_or_unknown_is_accepted(minutes: int | None) -> None:
    check_active_time(minutes)


@pytest.mark.parametrize("minutes", [0, -5, ACTIVE_TIME_MAX_MINUTES + 1])
def test_active_time_outside_a_day_is_refused(minutes: int) -> None:
    with pytest.raises(InvalidActiveTimeError) as caught:
        check_active_time(minutes)

    assert caught.value.loc == ("active_time_minutes",)


def test_recipe_has_at_most_forty_lines() -> None:
    check_ingredients_count(RECIPE_INGREDIENTS_MAX)

    with pytest.raises(TooManyIngredientsError) as caught:
        check_ingredients_count(RECIPE_INGREDIENTS_MAX + 1)

    assert (caught.value.loc, caught.value.reason) == (("ingredients",), "too_many")


MEASURED = sorted(unit for unit in Unit if UNIT_DIMENSION[unit] is not Dimension.UNMEASURED)
UNMEASURED = sorted(unit for unit in Unit if UNIT_DIMENSION[unit] is Dimension.UNMEASURED)


@pytest.mark.parametrize("unit", MEASURED)
@pytest.mark.parametrize(
    "amount",
    ["0.001", "0.1", "0.1000", "1E+3", "10000", "10000.000"],
)
def test_measured_amount_up_to_ten_thousand_with_three_decimals_is_accepted(
    unit: Unit, amount: str
) -> None:
    check_amount(Decimal(amount), unit, 0)


@pytest.mark.parametrize("unit", UNMEASURED)
def test_unmeasured_unit_takes_no_amount(unit: Unit) -> None:
    check_amount(None, unit, 0)

    with pytest.raises(InvalidAmountError) as caught:
        check_amount(Decimal(1), unit, 4)

    assert (caught.value.loc, caught.value.reason) == (("ingredients", 4, "amount"), "not_allowed")


@pytest.mark.parametrize(
    ("amount", "reason"),
    [
        (None, "required"),
        ("0", "not_positive"),
        ("-0", "not_positive"),
        ("-1", "not_positive"),
        ("10000.001", "too_large"),
        ("1E+40", "too_large"),
        ("0.0001", "too_precise"),
        ("0.1005", "too_precise"),
    ],
)
@pytest.mark.parametrize("unit", MEASURED)
def test_bad_measured_amount_names_its_problem_and_line(
    unit: Unit, amount: str | None, reason: str
) -> None:
    with pytest.raises(InvalidAmountError) as caught:
        check_amount(None if amount is None else Decimal(amount), unit, 3)

    assert (caught.value.loc, caught.value.reason) == (("ingredients", 3, "amount"), reason)


def test_every_amount_problem_has_its_own_message() -> None:
    reasons = get_args(AmountProblem)
    messages = {InvalidAmountError(reason, 0).message for reason in reasons}

    assert len(messages) == len(reasons)


@pytest.mark.parametrize(("raw", "note"), [(None, None), ("  ", None), (" натереть ", "натереть")])
def test_blank_note_becomes_none(raw: str | None, note: str | None) -> None:
    assert normalize_note(raw, 0) == note


@pytest.mark.parametrize(
    ("raw", "reason"),
    [("я" * (INGREDIENT_NOTE_MAX_LENGTH + 1), "too_long"), ("а\x00", "bad_characters")],
    ids=["too_long", "control_character"],
)
def test_bad_note_names_its_problem_and_line(raw: str, reason: str) -> None:
    assert normalize_note("я" * INGREDIENT_NOTE_MAX_LENGTH, 2) == "я" * INGREDIENT_NOTE_MAX_LENGTH
    with pytest.raises(InvalidNoteError) as caught:
        normalize_note(raw, 2)

    assert (caught.value.loc, caught.value.reason) == (("ingredients", 2, "note"), reason)


def test_unknown_ingredient_names_its_line() -> None:
    assert UnknownIngredientError(5).loc == ("ingredients", 5, "ingredient_id")


def test_tag_name_is_trimmed_and_may_be_fifty_characters_long() -> None:
    assert normalize_tag_name("  Быстро \n") == "Быстро"
    assert TAG_NAME_MAX_LENGTH == 50
    assert normalize_tag_name("я" * 50) == "я" * 50


@pytest.mark.parametrize(
    ("raw", "reason"),
    [(" \t", "empty"), ("я" * 51, "too_long"), ("Быс\u00adтро", "bad_characters")],
    ids=["empty", "too_long", "invisible_character"],
)
def test_bad_tag_name_names_its_problem(raw: str, reason: str) -> None:
    with pytest.raises(InvalidTagNameError) as caught:
        normalize_tag_name(raw)

    assert (caught.value.loc, caught.value.reason) == (("name",), reason)


def test_every_tag_name_problem_has_its_own_message() -> None:
    reasons = get_args(LineProblem)

    assert len({InvalidTagNameError(reason).message for reason in reasons}) == len(reasons)


def test_recipe_has_at_most_ten_tags() -> None:
    assert RECIPE_TAGS_MAX == 10
    check_tags_count(10)

    with pytest.raises(TooManyTagsError) as caught:
        check_tags_count(11)

    assert (caught.value.loc, caught.value.reason) == (("tag_ids",), "too_many")


def test_unknown_tag_names_its_place_in_the_list() -> None:
    assert UnknownTagError(4).loc == ("tag_ids", 4)


@pytest.mark.parametrize(
    ("raw", "words"),
    [
        ("Борщ", ("борщ",)),
        ("  Салат   «Оливье» ", ("салат", "оливье")),
        ("Ёжики по-домашнему", ("ежики", "по", "домашнему")),
        ("Е\u0308жики", ("ежики",)),
        ("Пирог №1", ("пирог", "no1")),
        ("snake_case", ("snake_case",)),
        ("Суп, суп!", ("суп", "суп")),
        ("бо\x00рщ", ("бо", "рщ")),
        ("%", ()),
        ("🍲", ()),
        ("", ()),
    ],
)
def test_title_words_are_only_letters_digits_and_underscores(
    raw: str, words: tuple[str, ...]
) -> None:
    assert title_words(raw) == words


def test_every_word_of_a_title_key_starts_after_a_space() -> None:
    assert title_key("Салат «Оливье»") == " салат оливье"
    assert title_key("🍲") == ""
