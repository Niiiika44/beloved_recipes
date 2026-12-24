from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Final
from uuid import UUID

from app.modules.catalog.domain.enums import Unit


class Unset(Enum):
    UNSET = 0


UNSET: Final = Unset.UNSET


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


@dataclass(frozen=True, slots=True)
class NewIngredientDTO:
    name: str
    category_id: UUID | None
    default_unit: Unit | None


@dataclass(frozen=True, slots=True)
class IngredientChangesDTO:
    name: str | None = None
    category_id: UUID | Unset | None = UNSET
    default_unit: Unit | Unset | None = UNSET


@dataclass(frozen=True, slots=True)
class RecipeLineInputDTO:
    ingredient_id: UUID
    amount: Decimal | None
    unit: Unit
    note: str | None


@dataclass(frozen=True, slots=True)
class RecipeInputDTO:
    title: str
    instructions: str
    active_time_minutes: int | None
    ingredients: tuple[RecipeLineInputDTO, ...]
    tag_ids: tuple[UUID, ...] = ()


@dataclass(frozen=True, slots=True)
class FieldChangeDTO[T]:
    old: T
    new: T


@dataclass(frozen=True, slots=True)
class RecipeChangesDTO:
    title: FieldChangeDTO[str] | None = None
    instructions: FieldChangeDTO[str] | None = None
    active_time_minutes: FieldChangeDTO[int | None] | None = None
    ingredients: FieldChangeDTO[tuple[RecipeLineInputDTO, ...]] | None = None
    tag_ids: FieldChangeDTO[tuple[UUID, ...]] | None = None


@dataclass(frozen=True, slots=True)
class RecipeLineDTO:
    ingredient: IngredientDTO
    amount: Decimal | None
    unit: Unit
    note: str | None


@dataclass(frozen=True, slots=True)
class RecipeDTO:
    id: UUID
    title: str
    instructions: str
    active_time_minutes: int | None
    ingredients: tuple[RecipeLineDTO, ...]
    tag_ids: tuple[UUID, ...]


@dataclass(frozen=True, slots=True)
class RecipeFiltersDTO:
    tag_ids: tuple[UUID, ...]
    ingredient_ids: tuple[UUID, ...]
    category_ids: tuple[UUID, ...]
    max_active_time: int | None


@dataclass(frozen=True, slots=True)
class RecipeCursorDTO:
    key: datetime | str | int | None
    id: UUID


@dataclass(frozen=True, slots=True)
class RecipeSummaryDTO:
    id: UUID
    title: str
    active_time_minutes: int | None
    tag_ids: tuple[UUID, ...]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RecipePageDTO:
    items: tuple[RecipeSummaryDTO, ...]
    next_cursor: RecipeCursorDTO | None


@dataclass(frozen=True, slots=True)
class TagDTO:
    id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class TagUsageDTO:
    tag: TagDTO
    recipe_count: int
