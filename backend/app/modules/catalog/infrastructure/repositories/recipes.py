from collections import defaultdict
from collections.abc import Collection
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Row, delete, func, insert, literal, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.modules.catalog.domain.enums import RecipeSort
from app.modules.catalog.infrastructure.models import (
    RECIPE_TIME_KEY,
    RECIPE_TIME_UNKNOWN,
    Image,
    Ingredient,
    IngredientCategory,
    Recipe,
    RecipeIngredient,
    RecipeTag,
)
from app.modules.catalog.infrastructure.repositories.images import image_dto
from app.modules.catalog.service.dto import (
    ImageDTO,
    IngredientDTO,
    RecipeCursorDTO,
    RecipeDTO,
    RecipeFiltersDTO,
    RecipeInputDTO,
    RecipeLineDTO,
    RecipeSummaryDTO,
)

SORT_KEYS: dict[RecipeSort, ColumnElement[Any]] = {
    RecipeSort.NEWEST: Recipe.created_at.expression,
    RecipeSort.TITLE: Recipe.title.expression,
    RecipeSort.ACTIVE_TIME: RECIPE_TIME_KEY,
}


def _has_all_tags(tag_ids: tuple[UUID, ...]) -> ColumnElement[bool]:
    found = (
        select(func.count())
        .select_from(RecipeTag)
        .where(RecipeTag.recipe_id == Recipe.id, RecipeTag.tag_id.in_(tag_ids))
        .correlate(Recipe)
        .scalar_subquery()
    )
    return found == len(tag_ids)


def _has_all_ingredients(ingredient_ids: tuple[UUID, ...]) -> ColumnElement[bool]:
    found = (
        select(func.count(RecipeIngredient.ingredient_id.distinct()))
        .where(
            RecipeIngredient.recipe_id == Recipe.id,
            RecipeIngredient.ingredient_id.in_(ingredient_ids),
        )
        .correlate(Recipe)
        .scalar_subquery()
    )
    return found == len(ingredient_ids)


def _has_all_categories(category_ids: tuple[UUID, ...]) -> ColumnElement[bool]:
    wanted = aliased(IngredientCategory)
    found = (
        select(func.count(wanted.id.distinct()))
        .select_from(RecipeIngredient)
        .join(Ingredient, Ingredient.id == RecipeIngredient.ingredient_id)
        .join(IngredientCategory, IngredientCategory.id == Ingredient.category_id)
        .join(wanted, wanted.id.in_([IngredientCategory.id, IngredientCategory.parent_id]))
        .where(RecipeIngredient.recipe_id == Recipe.id, wanted.id.in_(category_ids))
        .correlate(Recipe)
        .scalar_subquery()
    )
    return found == len(category_ids)


def _conditions(filters: RecipeFiltersDTO, words: tuple[str, ...]) -> list[ColumnElement[bool]]:
    conditions = [Recipe.search_title.contains(f" {word}", autoescape=True) for word in words]
    if filters.tag_ids:
        conditions.append(_has_all_tags(filters.tag_ids))
    if filters.ingredient_ids:
        conditions.append(_has_all_ingredients(filters.ingredient_ids))
    if filters.category_ids:
        conditions.append(_has_all_categories(filters.category_ids))
    if filters.max_active_time is not None:
        conditions.append(Recipe.active_time_minutes <= filters.max_active_time)
    return conditions


class SqlRecipeRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    def _line(self, row: Row[Any]) -> RecipeLineDTO:
        return RecipeLineDTO(
            ingredient=IngredientDTO(
                id=row.ingredient_id,
                name=row.name,
                category_id=row.category_id,
                default_unit=row.default_unit,
                is_local=row.workspace_id is not None,
            ),
            amount=row.amount,
            unit=row.unit,
            note=row.note,
        )

    async def _lines(self, recipe_id: UUID) -> tuple[RecipeLineDTO, ...]:
        rows = await self._session.execute(
            select(
                RecipeIngredient.ingredient_id,
                RecipeIngredient.amount,
                RecipeIngredient.unit,
                RecipeIngredient.note,
                Ingredient.name,
                Ingredient.category_id,
                Ingredient.default_unit,
                Ingredient.workspace_id,
            )
            .join(Ingredient, Ingredient.id == RecipeIngredient.ingredient_id)
            .where(RecipeIngredient.recipe_id == recipe_id)
            .order_by(RecipeIngredient.position)
        )
        return tuple(self._line(row) for row in rows)

    async def _tag_ids(self, recipe_id: UUID) -> tuple[UUID, ...]:
        query = (
            select(RecipeTag.tag_id)
            .where(RecipeTag.recipe_id == recipe_id)
            .order_by(RecipeTag.tag_id)
        )
        result = await self._session.execute(query)
        return tuple(result.scalars())

    async def _image(self, image_id: UUID | None) -> ImageDTO | None:
        if image_id is None:
            return None
        return (await self._images([image_id])).get(image_id)

    async def _images(self, image_ids: Collection[UUID]) -> dict[UUID, ImageDTO]:
        if not image_ids:
            return {}
        query = select(Image).where(Image.id.in_(image_ids))
        result = await self._session.execute(query.execution_options(populate_existing=True))
        return {image.id: image_dto(image) for image in result.scalars()}

    async def _tags_by_recipe(self, recipe_ids: Collection[UUID]) -> dict[UUID, tuple[UUID, ...]]:
        query = (
            select(RecipeTag.recipe_id, RecipeTag.tag_id)
            .where(RecipeTag.recipe_id.in_(recipe_ids))
            .order_by(RecipeTag.tag_id)
        )
        tags: defaultdict[UUID, list[UUID]] = defaultdict(list)
        for row in await self._session.execute(query):
            tags[row.recipe_id].append(row.tag_id)
        return {recipe_id: tuple(tag_ids) for recipe_id, tag_ids in tags.items()}

    async def list_page(
        self,
        workspace_id: UUID,
        sort: RecipeSort,
        filters: RecipeFiltersDTO,
        words: tuple[str, ...],
        after: RecipeCursorDTO | None,
        limit: int,
    ) -> list[RecipeSummaryDTO]:
        key = SORT_KEYS[sort]
        descending = sort is RecipeSort.NEWEST
        query = select(
            Recipe.id,
            Recipe.title,
            Recipe.active_time_minutes,
            Recipe.created_at,
            Recipe.image_id,
        ).where(Recipe.workspace_id == workspace_id, *_conditions(filters, words))
        if after is not None:
            place = tuple_(key, Recipe.id)
            last = tuple_(
                literal(RECIPE_TIME_UNKNOWN if after.key is None else after.key),
                literal(after.id),
            )
            query = query.where(place < last if descending else place > last)
        order = (key.desc(), Recipe.id.desc()) if descending else (key, Recipe.id)
        rows = (await self._session.execute(query.order_by(*order).limit(limit))).all()
        if not rows:
            return []
        tags = await self._tags_by_recipe([row.id for row in rows])
        images = await self._images([row.image_id for row in rows if row.image_id is not None])
        return [
            RecipeSummaryDTO(
                id=row.id,
                title=row.title,
                active_time_minutes=row.active_time_minutes,
                tag_ids=tags.get(row.id, ()),
                created_at=row.created_at,
                image=images.get(row.image_id),
            )
            for row in rows
        ]

    async def count(self, workspace_id: UUID) -> int:
        query = select(func.count()).select_from(Recipe).where(Recipe.workspace_id == workspace_id)
        return await self._session.scalar(query) or 0

    async def create(
        self, workspace_id: UUID, user_id: UUID, recipe: RecipeInputDTO, search_title: str
    ) -> RecipeDTO:
        query = (
            insert(Recipe)
            .values(
                workspace_id=workspace_id,
                title=recipe.title,
                search_title=search_title,
                instructions=recipe.instructions,
                active_time_minutes=recipe.active_time_minutes,
                image_id=recipe.image_id,
                created_by=user_id,
                created_at=func.now(),
                updated_at=func.now(),
            )
            .returning(Recipe.id)
        )
        result = await self._session.execute(query)
        recipe_id = result.scalar_one()
        await self._write_lines(recipe_id, recipe)
        await self._write_tags(recipe_id, recipe.tag_ids)

        return RecipeDTO(
            id=recipe_id,
            title=recipe.title,
            instructions=recipe.instructions,
            active_time_minutes=recipe.active_time_minutes,
            ingredients=await self._lines(recipe_id),
            tag_ids=await self._tag_ids(recipe_id),
            image=await self._image(recipe.image_id),
        )

    async def replace(
        self, recipe_id: UUID, recipe: RecipeInputDTO, search_title: str
    ) -> RecipeDTO:
        await self._session.execute(
            update(Recipe)
            .where(Recipe.id == recipe_id)
            .values(
                title=recipe.title,
                search_title=search_title,
                instructions=recipe.instructions,
                active_time_minutes=recipe.active_time_minutes,
                image_id=recipe.image_id,
                updated_at=func.now(),
            )
        )
        await self._session.execute(
            delete(RecipeIngredient).where(RecipeIngredient.recipe_id == recipe_id)
        )
        await self._session.execute(delete(RecipeTag).where(RecipeTag.recipe_id == recipe_id))
        await self._write_lines(recipe_id, recipe)
        await self._write_tags(recipe_id, recipe.tag_ids)
        return RecipeDTO(
            id=recipe_id,
            title=recipe.title,
            instructions=recipe.instructions,
            active_time_minutes=recipe.active_time_minutes,
            ingredients=await self._lines(recipe_id),
            tag_ids=await self._tag_ids(recipe_id),
            image=await self._image(recipe.image_id),
        )

    async def delete(self, workspace_id: UUID, recipe_id: UUID) -> bool:
        query = (
            delete(Recipe)
            .where(Recipe.workspace_id == workspace_id, Recipe.id == recipe_id)
            .returning(Recipe.id)
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none() is not None

    async def _write_lines(self, recipe_id: UUID, recipe: RecipeInputDTO) -> None:
        if not recipe.ingredients:
            return
        lines = [
            {
                "recipe_id": recipe_id,
                "position": position,
                "ingredient_id": line.ingredient_id,
                "amount": line.amount,
                "unit": line.unit,
                "note": line.note,
            }
            for position, line in enumerate(recipe.ingredients)
        ]
        await self._session.execute(insert(RecipeIngredient).values(lines))

    async def _write_tags(self, recipe_id: UUID, tag_ids: tuple[UUID, ...]) -> None:
        if not tag_ids:
            return
        links = [{"recipe_id": recipe_id, "tag_id": tag_id} for tag_id in tag_ids]
        await self._session.execute(insert(RecipeTag).values(links))

    async def get(self, workspace_id: UUID, recipe_id: UUID) -> RecipeDTO | None:
        query = select(
            Recipe.id,
            Recipe.title,
            Recipe.instructions,
            Recipe.active_time_minutes,
            Recipe.image_id,
        ).where(Recipe.workspace_id == workspace_id, Recipe.id == recipe_id)
        result = await self._session.execute(query)
        recipe = result.one_or_none()
        if recipe is None:
            return None
        return RecipeDTO(
            id=recipe.id,
            title=recipe.title,
            instructions=recipe.instructions,
            active_time_minutes=recipe.active_time_minutes,
            ingredients=await self._lines(recipe_id),
            tag_ids=await self._tag_ids(recipe_id),
            image=await self._image(recipe.image_id),
        )

    async def find_used_images(self, image_ids: Collection[UUID]) -> set[UUID]:
        query = select(Recipe.image_id).where(Recipe.image_id.in_(image_ids))
        return {image_id for image_id in await self._session.scalars(query) if image_id is not None}
