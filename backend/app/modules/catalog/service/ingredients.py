from dataclasses import replace
from uuid import UUID

from app.core.exceptions import QuotaExceededError, WorkspaceNotFoundError
from app.core.text import ALLOWED_FORMAT_CHARACTERS, has_control_characters, search_key
from app.modules.catalog.domain.enums import MatchRank
from app.modules.catalog.domain.exceptions import (
    CategoryNotFoundError,
    IngredientExistsError,
    IngredientNotFoundError,
    IngredientReadOnlyError,
)
from app.modules.catalog.domain.ingredients import match_rank, normalize_ingredient_name
from app.modules.catalog.domain.quotas import LOCAL_INGREDIENTS_PER_WORKSPACE
from app.modules.catalog.service.dto import (
    UNSET,
    IngredientChangesDTO,
    IngredientDTO,
    IngredientMatchDTO,
    NewIngredientDTO,
)
from app.modules.catalog.service.ports.audit_events import AuditEvents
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


async def _hold_membership(access: WorkspaceAccessDTO, uow: UnitOfWork) -> None:
    if not await uow.guard.hold_membership(access.workspace_id, access.user_id):
        raise WorkspaceNotFoundError()


async def _lock_workspace(access: WorkspaceAccessDTO, uow: UnitOfWork) -> None:
    if not await uow.guard.lock_workspace(access.workspace_id):
        raise WorkspaceNotFoundError()
    await _hold_membership(access, uow)


async def _ensure_category_exists(category_id: UUID | None, uow: UnitOfWork) -> None:
    if category_id is not None and not await uow.categories.exists(category_id):
        raise CategoryNotFoundError()


async def _ensure_name_is_free(access: WorkspaceAccessDTO, key: str, uow: UnitOfWork) -> None:
    existing_id = await uow.ingredients.find_conflict(access.workspace_id, key)
    if existing_id is not None:
        raise IngredientExistsError(existing_id)


async def _own_ingredient(
    access: WorkspaceAccessDTO, ingredient_id: UUID, uow: UnitOfWork
) -> IngredientDTO:
    ingredient = await uow.ingredients.get_local_for_update(access.workspace_id, ingredient_id)
    if ingredient is not None:
        return ingredient
    if await uow.ingredients.is_global(ingredient_id):
        raise IngredientReadOnlyError()
    raise IngredientNotFoundError()


async def create_local_ingredient(
    access: WorkspaceAccessDTO,
    new: NewIngredientDTO,
    uow: UnitOfWork,
    audit: AuditEvents,
    quota: int = LOCAL_INGREDIENTS_PER_WORKSPACE,
) -> IngredientDTO:
    name = normalize_ingredient_name(new.name)
    key = search_key(name)
    async with uow:
        await _lock_workspace(access, uow)
        await _ensure_category_exists(new.category_id, uow)
        await _ensure_name_is_free(access, key, uow)
        if await uow.ingredients.count_local(access.workspace_id) >= quota:
            raise QuotaExceededError("local_ingredients", quota)
        ingredient_id = await uow.ingredients.create_local(
            access.workspace_id, access.user_id, name, key, new.category_id, new.default_unit
        )
        await uow.commit()
    audit.ingredient_created(access.workspace_id, access.user_id, ingredient_id)
    return IngredientDTO(
        id=ingredient_id,
        name=name,
        category_id=new.category_id,
        default_unit=new.default_unit,
        is_local=True,
    )


async def list_local_ingredients(
    access: WorkspaceAccessDTO, uow: UnitOfWork, quota: int = LOCAL_INGREDIENTS_PER_WORKSPACE
) -> list[IngredientDTO]:
    async with uow:
        return await uow.ingredients.list_local(access.workspace_id, limit=quota + 1)


async def update_local_ingredient(
    access: WorkspaceAccessDTO,
    ingredient_id: UUID,
    changes: IngredientChangesDTO,
    uow: UnitOfWork,
    audit: AuditEvents,
) -> IngredientDTO:
    name = None if changes.name is None else normalize_ingredient_name(changes.name)
    async with uow:
        await _lock_workspace(access, uow)
        current = await _own_ingredient(access, ingredient_id, uow)
        wanted = replace(
            current,
            name=current.name if name is None else name,
            category_id=(
                current.category_id if changes.category_id is UNSET else changes.category_id
            ),
            default_unit=(
                current.default_unit if changes.default_unit is UNSET else changes.default_unit
            ),
        )
        changed: list[str] = []
        if wanted.name != current.name:
            changed.append("name")
        if wanted.category_id != current.category_id:
            changed.append("category_id")
        if wanted.default_unit != current.default_unit:
            changed.append("default_unit")
        if not changed:
            return current
        key = search_key(wanted.name)
        if key != search_key(current.name):
            await _ensure_name_is_free(access, key, uow)
        if "category_id" in changed:
            await _ensure_category_exists(wanted.category_id, uow)
        updated = await uow.ingredients.update_local(
            ingredient_id, wanted.name, key, wanted.category_id, wanted.default_unit
        )
        await uow.commit()
    audit.ingredient_updated(access.workspace_id, access.user_id, ingredient_id, fields=changed)
    return updated


async def delete_local_ingredient(
    access: WorkspaceAccessDTO, ingredient_id: UUID, uow: UnitOfWork, audit: AuditEvents
) -> None:
    async with uow:
        await _hold_membership(access, uow)
        await _own_ingredient(access, ingredient_id, uow)
        await uow.ingredients.delete_local(ingredient_id)
        await uow.commit()
    audit.ingredient_deleted(access.workspace_id, access.user_id, ingredient_id)
