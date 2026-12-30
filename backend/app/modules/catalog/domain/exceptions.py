from collections.abc import Mapping
from typing import ClassVar, Literal

from app.core.exceptions import (
    AlreadyExistsError,
    ConflictError,
    FieldError,
    NotFoundError,
    PermissionDeniedError,
)
from app.core.text import LineProblem

AmountProblem = Literal["not_allowed", "required", "not_positive", "too_large", "too_precise"]
UploadSizeProblem = Literal["not_positive", "too_large"]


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


class IngredientInUseError(ConflictError):
    code = "ingredient_in_use"

    def __init__(self) -> None:
        super().__init__("Ingredient is used in recipes")


class InvalidRecipeTitleError(FieldError):
    code = "recipe_title_invalid"
    field = "title"

    messages: ClassVar[Mapping[LineProblem, str]] = {
        "empty": "Recipe title is empty",
        "too_long": "Recipe title is too long",
        "bad_characters": "Recipe title contains control characters",
    }

    def __init__(self, reason: LineProblem):
        super().__init__(self.messages[reason], reason)


class InvalidInstructionsError(FieldError):
    code = "recipe_instructions_invalid"
    field = "instructions"

    def __init__(self) -> None:
        super().__init__("Recipe instructions are too long", "too_long")


class InvalidActiveTimeError(FieldError):
    code = "recipe_active_time_invalid"
    field = "active_time_minutes"

    def __init__(self) -> None:
        super().__init__("Active time is out of range", "out_of_range")


class TooManyIngredientsError(FieldError):
    code = "too_many_ingredients"
    field = "ingredients"

    def __init__(self) -> None:
        super().__init__("Recipe has too many ingredients", "too_many")


class InvalidAmountError(FieldError):
    code = "recipe_amount_invalid"
    field = "amount"

    messages: ClassVar[Mapping[AmountProblem, str]] = {
        "not_allowed": "This unit takes no amount",
        "required": "Amount is required for this unit",
        "not_positive": "Amount must be positive",
        "too_large": "Amount is too large",
        "too_precise": "Amount has too many decimal places",
    }

    def __init__(self, reason: AmountProblem, index: int):
        super().__init__(self.messages[reason], reason, ("ingredients", index, self.field))


class InvalidNoteError(FieldError):
    code = "recipe_note_invalid"
    field = "note"

    messages: ClassVar[Mapping[LineProblem, str]] = {
        "empty": "Ingredient note is empty",
        "too_long": "Ingredient note is too long",
        "bad_characters": "Ingredient note contains control characters",
    }

    def __init__(self, reason: LineProblem, index: int):
        super().__init__(self.messages[reason], reason, ("ingredients", index, self.field))


class UnknownIngredientError(FieldError):
    code = "unknown_ingredient"
    field = "ingredient_id"

    def __init__(self, index: int):
        super().__init__("Ingredient is not found", "not_found", ("ingredients", index, self.field))


class RecipeNotFoundError(NotFoundError):
    code = "recipe_not_found"

    def __init__(self) -> None:
        super().__init__("Recipe is not found")


class TooManyTagsError(FieldError):
    code = "too_many_tags"
    field = "tag_ids"

    def __init__(self) -> None:
        super().__init__("Recipe has too many tags", "too_many")


class InvalidTagNameError(FieldError):
    code = "tag_name_invalid"
    field = "name"

    messages: ClassVar[Mapping[LineProblem, str]] = {
        "empty": "Tag name is empty",
        "too_long": "Tag name is too long",
        "bad_characters": "Tag name contains control characters",
    }

    def __init__(self, reason: LineProblem):
        super().__init__(self.messages[reason], reason, (self.field,))


class UnknownTagError(FieldError):
    code = "unknown_tag"
    field = "tag_id"

    def __init__(self, index: int):
        super().__init__("Tag is not found", "not_found", ("tag_ids", index))


class TagExistsError(AlreadyExistsError):
    code = "tag_exists"


class TagNotFoundError(NotFoundError):
    code = "tag_not_found"

    def __init__(self) -> None:
        super().__init__("Tag is not found")


class InvalidUploadSizeError(FieldError):
    code = "upload_size_invalid"
    field = "declared_bytes"

    messages: ClassVar[Mapping[UploadSizeProblem, str]] = {
        "not_positive": "Upload size must be positive",
        "too_large": "Upload is too large",
    }

    def __init__(self, reason: UploadSizeProblem):
        super().__init__(self.messages[reason], reason)


class ImageNotFoundError(NotFoundError):
    code = "image_not_found"

    def __init__(self) -> None:
        super().__init__("Image is not found")


class ImageNotUploadedError(ConflictError):
    code = "image_not_uploaded"

    def __init__(self) -> None:
        super().__init__("Image file is missing or has another size")


class ImageNotUploadableError(ConflictError):
    code = "image_not_uploadable"

    def __init__(self) -> None:
        super().__init__("Image is failed or being deleted")


class UnknownImageError(FieldError):
    code = "unknown_image"
    field = "image_id"

    def __init__(self) -> None:
        super().__init__("Image is not found", "not_found")
