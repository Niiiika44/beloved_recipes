from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class CategoryDTO:
    id: UUID
    name: str
    parent_id: UUID | None
    position: int
