import re
from decimal import Decimal

from app.core.text import line_problem, normalize_line, normalize_text, search_key
from app.modules.catalog.domain.enums import Dimension, Unit
from app.modules.catalog.domain.exceptions import (
    InvalidActiveTimeError,
    InvalidAmountError,
    InvalidInstructionsError,
    InvalidNoteError,
    InvalidRecipeTitleError,
    TooManyIngredientsError,
    TooManyTagsError,
)
from app.modules.catalog.domain.units import UNIT_DIMENSION

RECIPE_TITLE_MAX_LENGTH = 200
RECIPE_INSTRUCTIONS_MAX_LENGTH = 20_000
RECIPE_INGREDIENTS_MAX = 40
INGREDIENT_NOTE_MAX_LENGTH = 200
ACTIVE_TIME_MAX_MINUTES = 1440
AMOUNT_MAX = Decimal(10_000)
AMOUNT_DECIMALS = 3
RECIPE_TAGS_MAX = 10


def normalize_recipe_title(raw: str) -> str:
    title = normalize_line(raw)
    problem = line_problem(title, RECIPE_TITLE_MAX_LENGTH)
    if problem is not None:
        raise InvalidRecipeTitleError(problem)
    return title


def title_words(raw: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\w+", search_key(raw)))


def title_key(title: str) -> str:
    return "".join(f" {word}" for word in title_words(title))


def normalize_instructions(raw: str) -> str:
    instructions = normalize_text(raw)
    if len(instructions) > RECIPE_INSTRUCTIONS_MAX_LENGTH:
        raise InvalidInstructionsError()
    return instructions


def check_active_time(minutes: int | None) -> None:
    if minutes is not None and not 1 <= minutes <= ACTIVE_TIME_MAX_MINUTES:
        raise InvalidActiveTimeError()


def check_ingredients_count(count: int) -> None:
    if count > RECIPE_INGREDIENTS_MAX:
        raise TooManyIngredientsError()


def check_amount(amount: Decimal | None, unit: Unit, index: int) -> None:
    if UNIT_DIMENSION[unit] is Dimension.UNMEASURED:
        if amount is not None:
            raise InvalidAmountError("not_allowed", index)
        return
    if amount is None:
        raise InvalidAmountError("required", index)
    if amount <= 0:
        raise InvalidAmountError("not_positive", index)
    if amount > AMOUNT_MAX:
        raise InvalidAmountError("too_large", index)
    if amount != round(amount, AMOUNT_DECIMALS):
        raise InvalidAmountError("too_precise", index)


def normalize_note(raw: str | None, index: int) -> str | None:
    if raw is None:
        return None
    note = normalize_line(raw)
    if not note:
        return None
    problem = line_problem(note, INGREDIENT_NOTE_MAX_LENGTH)
    if problem is not None:
        raise InvalidNoteError(problem, index)
    return note


def check_tags_count(count: int) -> None:
    if count > RECIPE_TAGS_MAX:
        raise TooManyTagsError()
