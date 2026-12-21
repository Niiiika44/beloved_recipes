from dataclasses import dataclass
from uuid import UUID

from app.modules.catalog.domain.enums import Unit


@dataclass(frozen=True, slots=True)
class CategoryDTO:
    id: UUID
    name: str
    parent_id: UUID | None
    position: int


@dataclass(frozen=True, slots=True)
class IngredientDTO:
    id: UUID
    name: str
    category_id: UUID | None
    default_unit: Unit | None
    is_local: bool


@dataclass(frozen=True, slots=True)
class IngredientMatchDTO:
    ingredient: IngredientDTO
    matched_alias: str | None
