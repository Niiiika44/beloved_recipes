from dataclasses import replace
from datetime import datetime
from uuid import UUID

from app.core.exceptions import EditConflictError, QuotaExceededError
from app.modules.catalog.domain.enums import RecipeSort
from app.modules.catalog.domain.exceptions import (
    RecipeNotFoundError,
    UnknownImageError,
    UnknownIngredientError,
    UnknownTagError,
)
from app.modules.catalog.domain.quotas import RECIPES_PER_WORKSPACE
from app.modules.catalog.domain.recipes import (
    check_active_time,
    check_amount,
    check_ingredients_count,
    check_tags_count,
    normalize_instructions,
    normalize_note,
    normalize_recipe_title,
    title_key,
    title_words,
)
from app.modules.catalog.service.dto import (
    FieldChangeDTO,
    RecipeChangesDTO,
    RecipeCursorDTO,
    RecipeDTO,
    RecipeFiltersDTO,
    RecipeInputDTO,
    RecipeLineInputDTO,
    RecipePageDTO,
    RecipeSummaryDTO,
)
from app.modules.catalog.service.image_views import with_urls
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.image_urls import ImageUrls
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.catalog.service.workspace_lock import lock_workspace
from app.modules.identity.service.dto import WorkspaceAccessDTO

EDITED_FIELDS = (
    "title",
    "instructions",
    "active_time_minutes",
    "ingredients",
    "tag_ids",
    "image_id",
)


def _checked_lines(lines: tuple[RecipeLineInputDTO, ...]) -> tuple[RecipeLineInputDTO, ...]:
    check_ingredients_count(len(lines))
    checked = []
    for index, line in enumerate(lines):
        check_amount(line.amount, line.unit, index)
        checked.append(replace(line, note=normalize_note(line.note, index)))
    return tuple(checked)


def _distinct_tags(tag_ids: tuple[UUID, ...]) -> tuple[UUID, ...]:
    distinct = tuple(dict.fromkeys(tag_ids))
    check_tags_count(len(distinct))
    return distinct


def _checked(recipe: RecipeInputDTO) -> RecipeInputDTO:
    title = normalize_recipe_title(recipe.title)
    instructions = normalize_instructions(recipe.instructions)
    check_active_time(recipe.active_time_minutes)
    return RecipeInputDTO(
        title=title,
        instructions=instructions,
        active_time_minutes=recipe.active_time_minutes,
        ingredients=_checked_lines(recipe.ingredients),
        tag_ids=_distinct_tags(recipe.tag_ids),
        image_id=recipe.image_id,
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


async def _ensure_tags(
    access: WorkspaceAccessDTO, sent: tuple[UUID, ...], wanted: set[UUID], uow: UnitOfWork
) -> None:
    existing = await uow.tags.find_existing(access.workspace_id, wanted)
    for index, tag_id in enumerate(sent):
        if tag_id in wanted and tag_id not in existing:
            raise UnknownTagError(index)


async def _ensure_image(access: WorkspaceAccessDTO, image_id: UUID | None, uow: UnitOfWork) -> None:
    if image_id is not None and not await uow.images.lock_attachable(access.workspace_id, image_id):
        raise UnknownImageError()


def _merge[T](field: str, current: T, change: FieldChangeDTO[T] | None, conflicts: list[str]) -> T:
    if change is None or change.new == current:
        return current
    if change.old != current:
        conflicts.append(field)
    return change.new


def _added_tags(change: FieldChangeDTO[tuple[UUID, ...]]) -> set[UUID]:
    return set(change.new) - set(change.old)


def _merge_tags(
    current: tuple[UUID, ...], change: FieldChangeDTO[tuple[UUID, ...]] | None
) -> tuple[UUID, ...]:
    if change is None:
        return current
    removed = set(change.old) - set(change.new)
    merged = (set(current) | _added_tags(change)) - removed
    if merged == set(current):
        return current
    check_tags_count(len(merged))
    return tuple(sorted(merged))


def _as_input(recipe: RecipeDTO) -> RecipeInputDTO:
    return RecipeInputDTO(
        title=recipe.title,
        instructions=recipe.instructions,
        active_time_minutes=recipe.active_time_minutes,
        ingredients=tuple(
            RecipeLineInputDTO(line.ingredient.id, line.amount, line.unit, line.note)
            for line in recipe.ingredients
        ),
        tag_ids=recipe.tag_ids,
        image_id=None if recipe.image is None else recipe.image.id,
    )


def _shown[T: (RecipeDTO, RecipeSummaryDTO)](
    recipe: T, access: WorkspaceAccessDTO, urls: ImageUrls
) -> T:
    if recipe.image is None:
        return recipe
    return replace(recipe, image=with_urls(recipe.image, access.workspace_id, urls))


async def create_recipe(
    access: WorkspaceAccessDTO,
    recipe: RecipeInputDTO,
    uow: UnitOfWork,
    audit: AuditEvents,
    urls: ImageUrls,
    quota: int = RECIPES_PER_WORKSPACE,
) -> RecipeDTO:
    recipe_checked = _checked(recipe)
    async with uow:
        await lock_workspace(access, uow)
        if await uow.recipes.count(access.workspace_id) >= quota:
            raise QuotaExceededError("recipes", quota)
        await _ensure_usable(access, recipe_checked.ingredients, uow)
        await _ensure_tags(access, recipe.tag_ids, set(recipe_checked.tag_ids), uow)
        await _ensure_image(access, recipe_checked.image_id, uow)
        created = await uow.recipes.create(
            access.workspace_id, access.user_id, recipe_checked, title_key(recipe_checked.title)
        )
        await uow.commit()
    audit.recipe_created(access.workspace_id, access.user_id, created.id)
    return _shown(created, access, urls)


async def get_recipe(
    access: WorkspaceAccessDTO, recipe_id: UUID, uow: UnitOfWork, urls: ImageUrls
) -> RecipeDTO:
    async with uow:
        recipe = await uow.recipes.get(access.workspace_id, recipe_id)
    if recipe is None:
        raise RecipeNotFoundError()
    return _shown(recipe, access, urls)


def _sort_key(recipe: RecipeSummaryDTO, sort: RecipeSort) -> datetime | str | int | None:
    match sort:
        case RecipeSort.NEWEST:
            return recipe.created_at
        case RecipeSort.TITLE:
            return recipe.title
        case RecipeSort.ACTIVE_TIME:
            return recipe.active_time_minutes


def _distinct_filters(filters: RecipeFiltersDTO) -> RecipeFiltersDTO:
    return replace(
        filters,
        tag_ids=tuple(dict.fromkeys(filters.tag_ids)),
        ingredient_ids=tuple(dict.fromkeys(filters.ingredient_ids)),
        category_ids=tuple(dict.fromkeys(filters.category_ids)),
    )


async def list_recipes(
    access: WorkspaceAccessDTO,
    sort: RecipeSort,
    filters: RecipeFiltersDTO,
    title: str,
    after: RecipeCursorDTO | None,
    limit: int,
    uow: UnitOfWork,
    urls: ImageUrls,
) -> RecipePageDTO:
    words = title_words(title)
    if title.strip() and not words:
        return RecipePageDTO(items=(), next_cursor=None)
    async with uow:
        found = await uow.recipes.list_page(
            access.workspace_id, sort, _distinct_filters(filters), words, after, limit + 1
        )
    items = tuple(_shown(recipe, access, urls) for recipe in found[:limit])
    if len(found) <= limit:
        return RecipePageDTO(items=items, next_cursor=None)
    last = items[-1]
    return RecipePageDTO(
        items=items, next_cursor=RecipeCursorDTO(key=_sort_key(last, sort), id=last.id)
    )


async def update_recipe(
    access: WorkspaceAccessDTO,
    recipe_id: UUID,
    changes: RecipeChangesDTO,
    uow: UnitOfWork,
    audit: AuditEvents,
    urls: ImageUrls,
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
            image_id=_merge("image_id", before.image_id, checked.image_id, conflicts),
        )
        if conflicts:
            raise EditConflictError(tuple(conflicts))
        wanted = replace(wanted, tag_ids=_merge_tags(before.tag_ids, checked.tag_ids))
        changed = [
            field for field in EDITED_FIELDS if getattr(wanted, field) != getattr(before, field)
        ]
        if not changed:
            return _shown(current, access, urls)
        if "ingredients" in changed:
            await _ensure_usable(access, wanted.ingredients, uow)
        if checked.tag_ids is not None and "tag_ids" in changed:
            await _ensure_tags(access, checked.tag_ids.new, _added_tags(checked.tag_ids), uow)
        if "image_id" in changed:
            await _ensure_image(access, wanted.image_id, uow)
        updated = await uow.recipes.replace(recipe_id, wanted, title_key(wanted.title))
        if "image_id" in changed and before.image_id is not None:
            await uow.images.release(before.image_id)
        await uow.commit()
    audit.recipe_updated(access.workspace_id, access.user_id, recipe_id, fields=changed)
    return _shown(updated, access, urls)


async def delete_recipe(
    access: WorkspaceAccessDTO, recipe_id: UUID, uow: UnitOfWork, audit: AuditEvents
) -> None:
    async with uow:
        await lock_workspace(access, uow)
        recipe = await uow.recipes.get(access.workspace_id, recipe_id)
        if recipe is None:
            raise RecipeNotFoundError()
        await uow.recipes.delete(access.workspace_id, recipe_id)
        if recipe.image is not None:
            await uow.images.release(recipe.image.id)
        await uow.commit()
    audit.recipe_deleted(access.workspace_id, access.user_id, recipe_id)
