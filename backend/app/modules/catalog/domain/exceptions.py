from collections.abc import Mapping
from typing import ClassVar

from app.core.exceptions import (
    AlreadyExistsError,
    FieldError,
    NotFoundError,
    PermissionDeniedError,
)
from app.core.text import LineProblem


class InvalidIngredientNameError(FieldError):
    code = "ingredient_name_invalid"
    field = "name"

    messages: ClassVar[Mapping[LineProblem, str]] = {
        "empty": "Ingredient name is empty",
        "too_long": "Ingredient name is too long",
        "bad_characters": "Ingredient name contains control characters",
    }

    def __init__(self, reason: LineProblem):
        super().__init__(self.messages[reason], reason)


class IngredientExistsError(AlreadyExistsError):
    code = "ingredient_exists"


class IngredientNotFoundError(NotFoundError):
    code = "ingredient_not_found"

    def __init__(self) -> None:
        super().__init__("Ingredient is not found")


class IngredientReadOnlyError(PermissionDeniedError):
    code = "ingredient_read_only"

    def __init__(self) -> None:
        super().__init__("Shared ingredients cannot be changed")


class CategoryNotFoundError(FieldError):
    code = "category_not_found"
    field = "category_id"

    def __init__(self) -> None:
        super().__init__("Category is not found", "not_found")
