from dataclasses import replace
from uuid import UUID

from app.core.exceptions import QuotaExceededError
from app.modules.catalog.domain.exceptions import RecipeNotFoundError, UnknownIngredientError
from app.modules.catalog.domain.quotas import RECIPES_PER_WORKSPACE
from app.modules.catalog.domain.recipes import (
    check_active_time,
    check_amount,
    check_ingredients_count,
    normalize_instructions,
    normalize_note,
    normalize_recipe_title,
)
from app.modules.catalog.service.dto import RecipeDTO, RecipeInputDTO
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.catalog.service.workspace_lock import lock_workspace
from app.modules.identity.service.dto import WorkspaceAccessDTO


def _checked(recipe: RecipeInputDTO) -> RecipeInputDTO:
    title = normalize_recipe_title(recipe.title)
    instructions = normalize_instructions(recipe.instructions)
    check_active_time(recipe.active_time_minutes)
    check_ingredients_count(len(recipe.ingredients))
    lines = []
    for index, line in enumerate(recipe.ingredients):
        check_amount(line.amount, line.unit, index)
        lines.append(replace(line, note=normalize_note(line.note, index)))
    return RecipeInputDTO(
        title=title,
        instructions=instructions,
        active_time_minutes=recipe.active_time_minutes,
        ingredients=tuple(lines),
    )


async def create_recipe(
    access: WorkspaceAccessDTO,
    recipe: RecipeInputDTO,
    uow: UnitOfWork,
    audit: AuditEvents,
    quota: int = RECIPES_PER_WORKSPACE,
) -> RecipeDTO:
    recipe_checked = _checked(recipe)
    async with uow:
        await lock_workspace(access, uow)
        if await uow.recipes.count(access.workspace_id) >= quota:
            raise QuotaExceededError("recipes", quota)
        ingredient_ids = {i.ingredient_id for i in recipe_checked.ingredients}
        usable = await uow.ingredients.find_usable(access.workspace_id, ingredient_ids)
        for index, line in enumerate(recipe_checked.ingredients):
            if line.ingredient_id not in usable:
                raise UnknownIngredientError(index)
        created = await uow.recipes.create(access.workspace_id, access.user_id, recipe_checked)
        await uow.commit()
    audit.recipe_created(access.workspace_id, access.user_id, created.id)
    return created


async def get_recipe(access: WorkspaceAccessDTO, recipe_id: UUID, uow: UnitOfWork) -> RecipeDTO:
    async with uow:
        recipe = await uow.recipes.get(access.workspace_id, recipe_id)
    if recipe is None:
        raise RecipeNotFoundError()
    return recipe
