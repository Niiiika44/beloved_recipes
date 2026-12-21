from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.catalog.domain.enums import Unit


class IngredientResponse(BaseModel):
    id: UUID = Field(..., description="Unique ingredient identifier")
    name: str = Field(..., description="Ingredient name")
    category_id: UUID | None = Field(..., description="Category; null if it is not set")
    default_unit: Unit | None = Field(
        ..., description="Unit to suggest in a recipe; null if there is none"
    )
    is_local: bool = Field(
        ..., description="True if the ingredient belongs to this workspace, false if it is shared"
    )


class IngredientMatchResponse(IngredientResponse):
    matched_alias: str | None = Field(
        ..., description="Alias that matched the query; null if the name matched"
    )


class IngredientMatchesResponse(BaseModel):
    items: list[IngredientMatchResponse] = Field(
        ..., description="Found ingredients, best matches first"
    )


class LocalIngredientsResponse(BaseModel):
    items: list[IngredientResponse] = Field(
        ..., description="Ingredients of this workspace in alphabetical order"
    )


class CreateIngredientRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., description="Ingredient name, up to 100 characters")
    category_id: UUID | None = Field(None, description="One of the ingredient categories")
    default_unit: Unit | None = Field(None, description="Unit to suggest in a recipe")


class UpdateIngredientRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", description="New ingredient name; omit to keep the current one")
    category_id: UUID | None = Field(
        None, description="New category; null removes it, omit to keep the current one"
    )
    default_unit: Unit | None = Field(
        None, description="New default unit; null removes it, omit to keep the current one"
    )
