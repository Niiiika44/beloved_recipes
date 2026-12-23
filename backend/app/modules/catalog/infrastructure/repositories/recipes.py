from typing import Any
from uuid import UUID

from sqlalchemy import Row, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.infrastructure.models import (
    Ingredient,
    Recipe,
    RecipeIngredient,
    RecipeTag,
)
from app.modules.catalog.service.dto import (
    IngredientDTO,
    RecipeDTO,
    RecipeInputDTO,
    RecipeLineDTO,
)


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

    async def count(self, workspace_id: UUID) -> int:
        query = select(func.count()).select_from(Recipe).where(Recipe.workspace_id == workspace_id)
        return await self._session.scalar(query) or 0

    async def create(self, workspace_id: UUID, user_id: UUID, recipe: RecipeInputDTO) -> RecipeDTO:
        query = (
            insert(Recipe)
            .values(
                workspace_id=workspace_id,
                title=recipe.title,
                instructions=recipe.instructions,
                active_time_minutes=recipe.active_time_minutes,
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
        )

    async def replace(self, recipe_id: UUID, recipe: RecipeInputDTO) -> RecipeDTO:
        await self._session.execute(
            update(Recipe)
            .where(Recipe.id == recipe_id)
            .values(
                title=recipe.title,
                instructions=recipe.instructions,
                active_time_minutes=recipe.active_time_minutes,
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
            Recipe.id, Recipe.title, Recipe.instructions, Recipe.active_time_minutes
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
        )
