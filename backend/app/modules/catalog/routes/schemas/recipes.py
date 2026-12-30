from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.api.pagination import CURSOR_MAX_LENGTH, PAGE_LIMIT_DEFAULT, PAGE_LIMIT_MAX
from app.modules.catalog.domain.enums import RecipeSort, Unit
from app.modules.catalog.domain.filters import (
    FILTER_CATEGORIES_MAX,
    FILTER_INGREDIENTS_MAX,
    FILTER_TAGS_MAX,
    TITLE_QUERY_MAX_LENGTH,
)
from app.modules.catalog.domain.recipes import ACTIVE_TIME_MAX_MINUTES, RECIPE_TITLE_MAX_LENGTH
from app.modules.catalog.routes.schemas.images import ImageCardResponse, ImageResponse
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
    image_id: UUID | None = Field(
        None, description="Image of this workspace, processed or not yet; null for none"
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
    image_id: FieldChange[UUID | None] | None = Field(
        None, description="Omit to keep the image; new null takes it off"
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
    image: ImageResponse | None = Field(..., description="Image of the recipe; null if none")


class RecipeListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sort: RecipeSort = Field(
        RecipeSort.NEWEST,
        description="newest first, by title, or by active time with unknown time last",
    )
    tag_id: list[UUID] = Field(
        default_factory=list,
        max_length=FILTER_TAGS_MAX,
        description="Only recipes with all of these tags; repeat the parameter for each",
    )
    ingredient_id: list[UUID] = Field(
        default_factory=list,
        max_length=FILTER_INGREDIENTS_MAX,
        description="Only recipes with all of these ingredients",
    )
    category_id: list[UUID] = Field(
        default_factory=list,
        max_length=FILTER_CATEGORIES_MAX,
        description="Only recipes with an ingredient from each of these categories"
        " or their subcategories",
    )
    max_active_time: int | None = Field(
        None,
        ge=1,
        le=ACTIVE_TIME_MAX_MINUTES,
        description="Only recipes known to take at most this many minutes",
    )
    q: str = Field(
        "",
        max_length=TITLE_QUERY_MAX_LENGTH,
        description="Only recipes whose title has words starting with each word given",
    )
    limit: int = Field(PAGE_LIMIT_DEFAULT, ge=1, le=PAGE_LIMIT_MAX, description="Recipes per page")
    cursor: str | None = Field(
        None,
        max_length=CURSOR_MAX_LENGTH,
        description="next_cursor of the previous page with the same sort and filters;"
        " omit for the first page",
    )


class RecipeSummaryResponse(BaseModel):
    id: UUID = Field(..., description="Unique recipe identifier")
    title: str = Field(..., description="Recipe title")
    active_time_minutes: int | None = Field(
        ..., description="Active cooking time in minutes; null if unknown"
    )
    tag_ids: list[UUID] = Field(..., description="Tags of the recipe; names are in the tag list")
    image: ImageCardResponse | None = Field(..., description="Image of the recipe; null if none")


class RecipePageResponse(BaseModel):
    items: list[RecipeSummaryResponse] = Field(..., description="Recipes in the requested order")
    next_cursor: str | None = Field(
        ..., description="Pass as cursor to get the next page; null on the last one"
    )


class _RecipeCursor(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID


class NewestCursor(_RecipeCursor):
    s: Literal["newest"] = "newest"
    k: AwareDatetime = Field(
        ge=datetime(1970, 1, 1, tzinfo=UTC), lt=datetime(9999, 1, 1, tzinfo=UTC)
    )


class TitleCursor(_RecipeCursor):
    s: Literal["title"] = "title"
    k: str = Field(max_length=RECIPE_TITLE_MAX_LENGTH, pattern=r"^[^\x00]*$")


class ActiveTimeCursor(_RecipeCursor):
    s: Literal["active_time"] = "active_time"
    k: int | None = Field(ge=1, le=ACTIVE_TIME_MAX_MINUTES)


RECIPE_CURSORS: dict[RecipeSort, type[NewestCursor | TitleCursor | ActiveTimeCursor]] = {
    RecipeSort.NEWEST: NewestCursor,
    RecipeSort.TITLE: TitleCursor,
    RecipeSort.ACTIVE_TIME: ActiveTimeCursor,
}
