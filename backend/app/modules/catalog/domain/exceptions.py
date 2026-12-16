from collections.abc import Mapping
from typing import ClassVar

from app.core.exceptions import FieldError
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
