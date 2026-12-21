from uuid import UUID

from pydantic import BaseModel, Field

from app.modules.catalog.domain.enums import Unit


class IngredientMatchResponse(BaseModel):
    id: UUID = Field(..., description="Unique ingredient identifier")
    name: str = Field(..., description="Ingredient name")
    category_id: UUID | None = Field(..., description="Category; null if it is not set")
    default_unit: Unit | None = Field(
        ..., description="Unit to suggest in a recipe; null if there is none"
    )
    is_local: bool = Field(
        ..., description="True if the ingredient belongs to this workspace, false if it is shared"
    )
    matched_alias: str | None = Field(
        ..., description="Alias that matched the query; null if the name matched"
    )


class IngredientMatchesResponse(BaseModel):
    items: list[IngredientMatchResponse] = Field(
        ..., description="Found ingredients, best matches first"
    )
