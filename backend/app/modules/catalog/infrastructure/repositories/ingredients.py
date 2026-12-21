from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Row, Select, String, cast, null, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.modules.catalog.infrastructure.models import Ingredient, IngredientAlias
from app.modules.catalog.service.dto import IngredientDTO, IngredientMatchDTO


class SqlIngredientRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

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
            ingredient=IngredientDTO(
                id=row.id,
                name=row.name,
                category_id=row.category_id,
                default_unit=row.default_unit,
                is_local=row.workspace_id is not None,
            ),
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
