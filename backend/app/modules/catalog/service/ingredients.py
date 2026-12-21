from uuid import UUID

from app.core.text import ALLOWED_FORMAT_CHARACTERS, has_control_characters, search_key
from app.modules.catalog.domain.enums import MatchRank
from app.modules.catalog.domain.ingredients import match_rank
from app.modules.catalog.service.dto import IngredientMatchDTO
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.service.dto import WorkspaceAccessDTO

INGREDIENT_SEARCH_MAX = 20


def _best_first(key: str, match: IngredientMatchDTO) -> tuple[MatchRank, bool, str, str]:
    name_key = search_key(match.ingredient.name)
    alias_key = None if match.matched_alias is None else search_key(match.matched_alias)
    rank = match_rank(key, name_key, alias_key)
    return rank, not match.ingredient.is_local, name_key, alias_key or ""


async def search_ingredients(
    access: WorkspaceAccessDTO, query: str, uow: UnitOfWork, limit: int
) -> list[IngredientMatchDTO]:
    key = search_key(query)
    if not key or has_control_characters(key, ALLOWED_FORMAT_CHARACTERS):
        return []
    async with uow:
        matches = await uow.ingredients.search(access.workspace_id, key, limit)
    found: dict[UUID, IngredientMatchDTO] = {}
    for match in sorted(matches, key=lambda match: _best_first(key, match)):
        found.setdefault(match.ingredient.id, match)
    return list(found.values())[:limit]
