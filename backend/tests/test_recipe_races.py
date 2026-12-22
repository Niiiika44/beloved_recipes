import asyncio
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from decimal import Decimal
from typing import Any

import pytest
from catalog_fakes import FakeCatalogAudit
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.exceptions import EditConflictError, QuotaExceededError
from app.modules.catalog.domain.enums import Unit
from app.modules.catalog.domain.exceptions import (
    IngredientInUseError,
    RecipeNotFoundError,
    UnknownIngredientError,
)
from app.modules.catalog.infrastructure.models import Ingredient, Recipe
from app.modules.catalog.infrastructure.repositories.ingredients import SqlIngredientRepository
from app.modules.catalog.infrastructure.repositories.recipes import SqlRecipeRepository
from app.modules.catalog.infrastructure.uow import SqlAlchemyCatalogUnitOfWork
from app.modules.catalog.service.dto import (
    FieldChangeDTO,
    RecipeChangesDTO,
    RecipeDTO,
    RecipeInputDTO,
    RecipeLineInputDTO,
)
from app.modules.catalog.service.ingredients import delete_local_ingredient
from app.modules.catalog.service.recipes import (
    create_recipe,
    delete_recipe,
    get_recipe,
    update_recipe,
)
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.infrastructure.models import Membership, User, Workspace
from app.modules.identity.service.dto import WorkspaceAccessDTO

Factory = async_sessionmaker[AsyncSession]


class Gate:
    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self.opened = asyncio.Event()

    async def meet(self) -> None:
        self.reached.set()
        async with asyncio.timeout(5):
            await self.opened.wait()


class GatedRecipes(SqlRecipeRepository):
    def __init__(self, session: AsyncSession, gate: Gate) -> None:
        super().__init__(session)
        self._gate = gate

    async def create(self, *args: Any) -> RecipeDTO:
        await self._gate.meet()
        return await super().create(*args)

    async def replace(self, *args: Any) -> RecipeDTO:
        await self._gate.meet()
        return await super().replace(*args)

    async def delete(self, *args: Any) -> bool:
        await self._gate.meet()
        return await super().delete(*args)


class GatedIngredients(SqlIngredientRepository):
    def __init__(self, session: AsyncSession, gate: Gate) -> None:
        super().__init__(session)
        self._gate = gate

    async def delete_local(self, ingredient_id: uuid.UUID) -> None:
        await self._gate.meet()
        await super().delete_local(ingredient_id)


class GatedUnitOfWork(SqlAlchemyCatalogUnitOfWork):
    def __init__(self, session_factory: Factory, gate: Gate) -> None:
        super().__init__(session_factory)
        self._gate = gate

    def _bind(self, session: AsyncSession) -> None:
        super()._bind(session)
        self.recipes = GatedRecipes(session, self._gate)
        self.ingredients = GatedIngredients(session, self._gate)


@pytest.fixture
async def factory(migrated_schema: None) -> AsyncIterator[Factory]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    yield get_session_factory()

    async with get_engine().begin() as connection:
        await connection.execute(text("DELETE FROM workspaces"))
        await connection.execute(text("DELETE FROM users"))
    await dispose_engine()


@pytest.fixture
async def access(factory: Factory) -> WorkspaceAccessDTO:
    async with factory() as session:
        user = User(email="cook@example.com", display_name="Cook", nickname="cook")
        workspace = Workspace(name="Дом")
        session.add_all([user, workspace])
        await session.flush()
        session.add(
            Membership(user_id=user.id, workspace_id=workspace.id, role=WorkspaceRole.OWNER)
        )
        await session.commit()
    return WorkspaceAccessDTO(workspace_id=workspace.id, user_id=user.id, role=WorkspaceRole.OWNER)


@pytest.fixture
async def kimchi(factory: Factory, access: WorkspaceAccessDTO) -> uuid.UUID:
    async with factory() as session:
        ingredient = Ingredient(name="Кимчи", search_name="кимчи", workspace_id=access.workspace_id)
        session.add(ingredient)
        await session.commit()
    return ingredient.id


async def _someone_waits_for_a_lock(factory: Factory) -> None:
    async with asyncio.timeout(5):
        while True:
            async with factory() as session:
                waiting = await session.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity"
                        " WHERE wait_event_type = 'Lock' AND datname = current_database()"
                    )
                )
            if waiting:
                return
            await asyncio.sleep(0.01)


async def _second_waits_for_the_first(
    factory: Factory,
    first: Callable[[SqlAlchemyCatalogUnitOfWork], Coroutine[Any, Any, object]],
    second: Callable[[SqlAlchemyCatalogUnitOfWork], Coroutine[Any, Any, object]],
) -> tuple[object, object]:
    gate = Gate()
    leading = asyncio.create_task(first(GatedUnitOfWork(factory, gate)))
    async with asyncio.timeout(5):
        await gate.reached.wait()
    following = asyncio.create_task(second(SqlAlchemyCatalogUnitOfWork(factory)))
    try:
        await _someone_waits_for_a_lock(factory)
    finally:
        gate.opened.set()
        outcomes = await asyncio.gather(leading, following, return_exceptions=True)
    return outcomes[0], outcomes[1]


def _recipe(*ingredients: uuid.UUID) -> RecipeInputDTO:
    lines = tuple(RecipeLineInputDTO(i, Decimal(1), Unit.G, None) for i in ingredients)
    return RecipeInputDTO("Рамен", "", None, lines)


async def _count(factory: Factory, model: type[Recipe] | type[Ingredient]) -> int:
    async with factory() as session:
        total = await session.scalar(select(func.count()).select_from(model))
    return total or 0


async def test_simultaneous_creations_do_not_exceed_the_quota(
    factory: Factory, access: WorkspaceAccessDTO
) -> None:
    created, refused = await _second_waits_for_the_first(
        factory,
        lambda uow: create_recipe(access, _recipe(), uow, FakeCatalogAudit(), quota=1),
        lambda uow: create_recipe(access, _recipe(), uow, FakeCatalogAudit(), quota=1),
    )

    assert isinstance(created, RecipeDTO)
    assert isinstance(refused, QuotaExceededError)
    assert await _count(factory, Recipe) == 1


async def test_ingredient_deleted_while_a_recipe_takes_it_is_in_use(
    factory: Factory, access: WorkspaceAccessDTO, kimchi: uuid.UUID
) -> None:
    created, refused = await _second_waits_for_the_first(
        factory,
        lambda uow: create_recipe(access, _recipe(kimchi), uow, FakeCatalogAudit()),
        lambda uow: delete_local_ingredient(access, kimchi, uow, FakeCatalogAudit()),
    )

    assert isinstance(created, RecipeDTO)
    assert isinstance(refused, IngredientInUseError)
    assert await _count(factory, Recipe) == 1


async def test_recipe_taking_an_ingredient_being_deleted_finds_it_unknown(
    factory: Factory, access: WorkspaceAccessDTO, kimchi: uuid.UUID
) -> None:
    deleted, refused = await _second_waits_for_the_first(
        factory,
        lambda uow: delete_local_ingredient(access, kimchi, uow, FakeCatalogAudit()),
        lambda uow: create_recipe(access, _recipe(kimchi), uow, FakeCatalogAudit()),
    )

    assert deleted is None
    assert isinstance(refused, UnknownIngredientError)
    assert refused.loc == ("ingredients", 0, "ingredient_id")
    assert await _count(factory, Recipe) == 0


async def _ramen(factory: Factory, access: WorkspaceAccessDTO) -> RecipeDTO:
    recipe = RecipeInputDTO("Рамен", "Варить", 15, ())
    return await create_recipe(
        access, recipe, SqlAlchemyCatalogUnitOfWork(factory), FakeCatalogAudit()
    )


def _edit(
    access: WorkspaceAccessDTO, recipe_id: uuid.UUID, changes: RecipeChangesDTO
) -> Callable[[SqlAlchemyCatalogUnitOfWork], Coroutine[Any, Any, object]]:
    return lambda uow: update_recipe(access, recipe_id, changes, uow, FakeCatalogAudit())


async def test_simultaneous_edits_of_different_fields_both_stay(
    factory: Factory, access: WorkspaceAccessDTO
) -> None:
    ramen = await _ramen(factory, access)

    first, second = await _second_waits_for_the_first(
        factory,
        _edit(access, ramen.id, RecipeChangesDTO(title=FieldChangeDTO("Рамен", "Мисо-рамен"))),
        _edit(access, ramen.id, RecipeChangesDTO(active_time_minutes=FieldChangeDTO(15, 30))),
    )

    assert isinstance(first, RecipeDTO)
    assert isinstance(second, RecipeDTO)
    stored = await get_recipe(access, ramen.id, SqlAlchemyCatalogUnitOfWork(factory))
    assert (stored.title, stored.active_time_minutes) == ("Мисо-рамен", 30)


async def test_simultaneous_edits_of_one_field_keep_the_first(
    factory: Factory, access: WorkspaceAccessDTO
) -> None:
    ramen = await _ramen(factory, access)

    first, second = await _second_waits_for_the_first(
        factory,
        _edit(access, ramen.id, RecipeChangesDTO(title=FieldChangeDTO("Рамен", "Мисо-рамен"))),
        _edit(access, ramen.id, RecipeChangesDTO(title=FieldChangeDTO("Рамен", "Шио-рамен"))),
    )

    assert isinstance(first, RecipeDTO)
    assert isinstance(second, EditConflictError)
    assert second.fields == ("title",)
    stored = await get_recipe(access, ramen.id, SqlAlchemyCatalogUnitOfWork(factory))
    assert stored.title == "Мисо-рамен"


async def test_edit_waiting_behind_a_deletion_finds_no_recipe(
    factory: Factory, access: WorkspaceAccessDTO
) -> None:
    ramen = await _ramen(factory, access)

    deleted, refused = await _second_waits_for_the_first(
        factory,
        lambda uow: delete_recipe(access, ramen.id, uow, FakeCatalogAudit()),
        _edit(access, ramen.id, RecipeChangesDTO(title=FieldChangeDTO("Рамен", "Мисо-рамен"))),
    )

    assert deleted is None
    assert isinstance(refused, RecipeNotFoundError)
    assert await _count(factory, Recipe) == 0
