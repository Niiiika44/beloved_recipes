from uuid import UUID

from pydantic import BaseModel, Field


class CategoryResponse(BaseModel):
    id: UUID = Field(..., description="Unique category identifier")
    name: str = Field(..., description="Category name")
    parent_id: UUID | None = Field(
        ..., description="Parent category; null if the category is top-level"
    )
    position: int = Field(..., description="Order among categories with the same parent")


class CategoriesResponse(BaseModel):
    items: list[CategoryResponse] = Field(
        ..., description="All categories as a flat list; build the tree by parent_id"
    )
