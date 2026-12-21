from dataclasses import dataclass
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
