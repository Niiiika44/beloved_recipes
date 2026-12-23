from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.catalog.domain.enums import Unit
from app.modules.catalog.routes.schemas.ingredients import IngredientResponse


class RecipeLineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ingredient_id: UUID = Field(..., description="A shared ingredient or one of this workspace")
    amount: Decimal | None = Field(
        ...,
        description="Number or string with a dot, up to three decimal places;"
        " null for pinch and to_taste",
    )
    unit: Unit = Field(..., description="Unit of the amount")
    note: str | None = Field(..., description="Note for this line, up to 200 characters, or null")


class CreateRecipeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., description="Recipe title, up to 200 characters")
    instructions: str = Field("", description="How to cook, up to 20 000 characters")
    active_time_minutes: int | None = Field(
        None, description="Active cooking time from 1 to 1440 minutes; null if unknown"
    )
    ingredients: list[RecipeLineRequest] = Field(
        default_factory=list, description="Up to 40 lines in the order to show them"
    )
    tag_ids: list[UUID] = Field(
        default_factory=list, description="Up to 10 tags of this workspace; repeats are ignored"
    )


class FieldChange[T](BaseModel):
    model_config = ConfigDict(extra="forbid")

    old: T = Field(
        ..., description="Value as it was read; the change applies only if it is still so"
    )
    new: T = Field(..., description="Value to write")


class UpdateRecipeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: FieldChange[str] | None = Field(None, description="Omit to keep the title")
    instructions: FieldChange[str] | None = Field(None, description="Omit to keep the text")
    active_time_minutes: FieldChange[int | None] | None = Field(
        None, description="Omit to keep the time; new null removes it"
    )
    ingredients: FieldChange[list[RecipeLineRequest]] | None = Field(
        None, description="Omit to keep the lines; new replaces all of them"
    )
    tag_ids: FieldChange[list[UUID]] | None = Field(
        None,
        description="Omit to keep the tags; only the difference between old and new is applied,"
        " so tags never cause a conflict",
    )


class RecipeLineResponse(BaseModel):
    ingredient: IngredientResponse = Field(..., description="Ingredient of this line")
    amount: Decimal | None = Field(
        ..., description="Amount as a string with three decimal places; null if unmeasured"
    )
    unit: Unit = Field(..., description="Unit of the amount")
    note: str | None = Field(..., description="Note for this line; null if there is none")


class RecipeResponse(BaseModel):
    id: UUID = Field(..., description="Unique recipe identifier")
    title: str = Field(..., description="Recipe title")
    instructions: str = Field(..., description="How to cook; may be empty")
    active_time_minutes: int | None = Field(
        ..., description="Active cooking time in minutes; null if unknown"
    )
    ingredients: list[RecipeLineResponse] = Field(..., description="Lines in their order")
    tag_ids: list[UUID] = Field(..., description="Tags of the recipe; names are in the tag list")
