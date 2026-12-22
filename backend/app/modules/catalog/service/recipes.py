from dataclasses import replace
from uuid import UUID

from app.core.exceptions import EditConflictError, QuotaExceededError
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
from app.modules.catalog.service.dto import (
    FieldChangeDTO,
    RecipeChangesDTO,
    RecipeDTO,
    RecipeInputDTO,
    RecipeLineInputDTO,
)
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.catalog.service.workspace_lock import lock_workspace
from app.modules.identity.service.dto import WorkspaceAccessDTO


def _checked_lines(lines: tuple[RecipeLineInputDTO, ...]) -> tuple[RecipeLineInputDTO, ...]:
    check_ingredients_count(len(lines))
    checked = []
    for index, line in enumerate(lines):
        check_amount(line.amount, line.unit, index)
        checked.append(replace(line, note=normalize_note(line.note, index)))
    return tuple(checked)


def _checked(recipe: RecipeInputDTO) -> RecipeInputDTO:
    title = normalize_recipe_title(recipe.title)
    instructions = normalize_instructions(recipe.instructions)
    check_active_time(recipe.active_time_minutes)
    return RecipeInputDTO(
        title=title,
        instructions=instructions,
        active_time_minutes=recipe.active_time_minutes,
        ingredients=_checked_lines(recipe.ingredients),
    )


def _checked_changes(changes: RecipeChangesDTO) -> RecipeChangesDTO:
    title, instructions = changes.title, changes.instructions
    if title is not None:
        title = replace(title, new=normalize_recipe_title(title.new))
    if instructions is not None:
        instructions = replace(instructions, new=normalize_instructions(instructions.new))
    if changes.active_time_minutes is not None:
        check_active_time(changes.active_time_minutes.new)
    ingredients = changes.ingredients
    if ingredients is not None:
        ingredients = replace(ingredients, new=_checked_lines(ingredients.new))
    return replace(changes, title=title, instructions=instructions, ingredients=ingredients)


async def _ensure_usable(
    access: WorkspaceAccessDTO, lines: tuple[RecipeLineInputDTO, ...], uow: UnitOfWork
) -> None:
    ingredient_ids = {line.ingredient_id for line in lines}
    usable = await uow.ingredients.find_usable(access.workspace_id, ingredient_ids)
    for index, line in enumerate(lines):
        if line.ingredient_id not in usable:
            raise UnknownIngredientError(index)


def _merge[T](field: str, current: T, change: FieldChangeDTO[T] | None, conflicts: list[str]) -> T:
    if change is None or change.new == current:
        return current
    if change.old != current:
        conflicts.append(field)
    return change.new


def _as_input(recipe: RecipeDTO) -> RecipeInputDTO:
    return RecipeInputDTO(
        title=recipe.title,
        instructions=recipe.instructions,
        active_time_minutes=recipe.active_time_minutes,
        ingredients=tuple(
            RecipeLineInputDTO(line.ingredient.id, line.amount, line.unit, line.note)
            for line in recipe.ingredients
        ),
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
        await _ensure_usable(access, recipe_checked.ingredients, uow)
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


async def update_recipe(
    access: WorkspaceAccessDTO,
    recipe_id: UUID,
    changes: RecipeChangesDTO,
    uow: UnitOfWork,
    audit: AuditEvents,
) -> RecipeDTO:
    checked = _checked_changes(changes)
    async with uow:
        await lock_workspace(access, uow)
        current = await uow.recipes.get(access.workspace_id, recipe_id)
        if current is None:
            raise RecipeNotFoundError()
        before = _as_input(current)
        conflicts: list[str] = []
        wanted = RecipeInputDTO(
            title=_merge("title", before.title, checked.title, conflicts),
            instructions=_merge(
                "instructions", before.instructions, checked.instructions, conflicts
            ),
            active_time_minutes=_merge(
                "active_time_minutes",
                before.active_time_minutes,
                checked.active_time_minutes,
                conflicts,
            ),
            ingredients=_merge("ingredients", before.ingredients, checked.ingredients, conflicts),
        )
        if conflicts:
            raise EditConflictError(tuple(conflicts))
        changed = [
            field
            for field in ("title", "instructions", "active_time_minutes", "ingredients")
            if getattr(wanted, field) != getattr(before, field)
        ]
        if not changed:
            return current
        if "ingredients" in changed:
            await _ensure_usable(access, wanted.ingredients, uow)
        updated = await uow.recipes.replace(recipe_id, wanted)
        await uow.commit()
    audit.recipe_updated(access.workspace_id, access.user_id, recipe_id, fields=changed)
    return updated


async def delete_recipe(
    access: WorkspaceAccessDTO, recipe_id: UUID, uow: UnitOfWork, audit: AuditEvents
) -> None:
    async with uow:
        await lock_workspace(access, uow)
        if not await uow.recipes.delete(access.workspace_id, recipe_id):
            raise RecipeNotFoundError()
        await uow.commit()
    audit.recipe_deleted(access.workspace_id, access.user_id, recipe_id)
