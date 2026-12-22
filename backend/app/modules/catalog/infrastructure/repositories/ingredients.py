from collections.abc import Collection
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Row,
    Select,
    String,
    cast,
    delete,
    exists,
    func,
    null,
    or_,
    select,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.modules.catalog.domain.enums import Unit
from app.modules.catalog.infrastructure.models import Ingredient, IngredientAlias, RecipeIngredient
from app.modules.catalog.service.dto import IngredientDTO, IngredientMatchDTO


class SqlIngredientRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    def _to_dto(self, source: Ingredient | Row[Any]) -> IngredientDTO:
        return IngredientDTO(
            id=source.id,
            name=source.name,
            category_id=source.category_id,
            default_unit=source.default_unit,
            is_local=source.workspace_id is not None,
        )

    def _matching(
        self,
        key: InstrumentedAttribute[str],
        prefix: str,
        limit: int,
        alias: ColumnElement[str] | InstrumentedAttribute[str],
    ) -> Select[Any]:
        starts = key.startswith(prefix, autoescape=True)
        after_space = key.contains(f" {prefix}", autoescape=True)
        after_hyphen = key.contains(f"-{prefix}", autoescape=True)
        return (
            select(
                Ingredient.id,
                Ingredient.name,
                Ingredient.category_id,
                Ingredient.default_unit,
                Ingredient.workspace_id,
                alias.label("matched_alias"),
            )
            .where(or_(starts, after_space, after_hyphen))
            .order_by(starts.desc(), key)
            .limit(limit)
        )

    def _to_match(self, row: Row[Any]) -> IngredientMatchDTO:
        return IngredientMatchDTO(
            ingredient=self._to_dto(row),
            matched_alias=row.matched_alias,
        )

    async def search(self, workspace_id: UUID, prefix: str, limit: int) -> list[IngredientMatchDTO]:
        no_alias = cast(null(), String)
        shared = self._matching(Ingredient.search_name, prefix, limit, no_alias).where(
            Ingredient.workspace_id.is_(None)
        )
        local = self._matching(Ingredient.search_name, prefix, limit, no_alias).where(
            Ingredient.workspace_id == workspace_id
        )
        by_alias = (
            self._matching(IngredientAlias.search_alias, prefix, limit, IngredientAlias.alias)
            .join(IngredientAlias, IngredientAlias.ingredient_id == Ingredient.id)
            .where(Ingredient.workspace_id.is_(None))
        )
        result = await self._session.execute(union_all(shared, local, by_alias))
        return [self._to_match(row) for row in result]

    async def find_conflict(self, workspace_id: UUID, search_name: str) -> UUID | None:
        shared = select(Ingredient.id).where(
            Ingredient.workspace_id.is_(None), Ingredient.search_name == search_name
        )
        local = select(Ingredient.id).where(
            Ingredient.workspace_id == workspace_id, Ingredient.search_name == search_name
        )
        by_alias = (
            select(Ingredient.id)
            .join(IngredientAlias, IngredientAlias.ingredient_id == Ingredient.id)
            .where(Ingredient.workspace_id.is_(None), IngredientAlias.search_alias == search_name)
        )
        result = await self._session.execute(union_all(shared, local, by_alias).limit(1))
        return result.scalar_one_or_none()

    async def count_local(self, workspace_id: UUID) -> int:
        query = (
            select(func.count())
            .select_from(Ingredient)
            .where(Ingredient.workspace_id == workspace_id)
        )
        total = await self._session.scalar(query)
        return total or 0

    async def create_local(
        self,
        workspace_id: UUID,
        user_id: UUID,
        name: str,
        search_name: str,
        category_id: UUID | None,
        default_unit: Unit | None,
    ) -> UUID:
        query = (
            insert(Ingredient).values(
                name=name,
                search_name=search_name,
                workspace_id=workspace_id,
                category_id=category_id,
                default_unit=default_unit,
                created_by=user_id,
                created_at=func.now(),
                updated_at=func.now(),
            )
        ).returning(Ingredient.id)
        result = await self._session.execute(query)
        return result.scalar_one()

    async def get_local_for_update(
        self, workspace_id: UUID, ingredient_id: UUID
    ) -> IngredientDTO | None:
        query = (
            select(Ingredient)
            .where(Ingredient.workspace_id == workspace_id, Ingredient.id == ingredient_id)
            .with_for_update()
        )
        result = await self._session.execute(query)
        ingredient = result.scalar_one_or_none()
        if ingredient is None:
            return None
        return self._to_dto(ingredient)

    async def is_global(self, ingredient_id: UUID) -> bool:
        query = select(Ingredient.id).where(
            Ingredient.id == ingredient_id, Ingredient.workspace_id.is_(None)
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none() is not None

    async def update_local(
        self,
        ingredient_id: UUID,
        name: str,
        search_name: str,
        category_id: UUID | None,
        default_unit: Unit | None,
    ) -> IngredientDTO:
        query = (
            update(Ingredient)
            .where(Ingredient.id == ingredient_id, Ingredient.workspace_id.is_not(None))
            .values(
                name=name,
                search_name=search_name,
                category_id=category_id,
                default_unit=default_unit,
                updated_at=func.now(),
            )
            .returning(Ingredient)
        )
        result = await self._session.execute(query)
        return self._to_dto(result.scalar_one())

    async def delete_local(self, ingredient_id: UUID) -> None:
        query = delete(Ingredient).where(
            Ingredient.workspace_id.is_not(None), Ingredient.id == ingredient_id
        )
        await self._session.execute(query)

    async def list_local(self, workspace_id: UUID, limit: int) -> list[IngredientDTO]:
        query = (
            select(Ingredient)
            .where(Ingredient.workspace_id == workspace_id)
            .limit(limit)
            .order_by(Ingredient.name.collate("ru-x-icu"), Ingredient.id)
        )
        result = await self._session.execute(query)
        ingredients = result.scalars()
        return [self._to_dto(i) for i in ingredients]

    async def find_usable(self, workspace_id: UUID, ingredient_ids: Collection[UUID]) -> set[UUID]:
        query = select(Ingredient.id).where(
            Ingredient.id.in_(ingredient_ids),
            or_(Ingredient.workspace_id.is_(None), Ingredient.workspace_id == workspace_id),
        )
        result = await self._session.execute(query)
        return set(result.scalars())

    async def is_used(self, ingredient_id: UUID) -> bool:
        query = select(exists().where(RecipeIngredient.ingredient_id == ingredient_id))
        return await self._session.scalar(query) or False
