import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Self

import pytest
from catalog_fakes import FakeCatalogAudit
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.exceptions import QuotaExceededError, WorkspaceNotFoundError
from app.modules.catalog.domain.enums import Unit
from app.modules.catalog.domain.exceptions import IngredientExistsError
from app.modules.catalog.infrastructure.repositories.ingredients import SqlIngredientRepository
from app.modules.catalog.infrastructure.uow import SqlAlchemyCatalogUnitOfWork
from app.modules.catalog.infrastructure.workspace_guard import SqlWorkspaceGuard
from app.modules.catalog.service.dto import IngredientChangesDTO, IngredientDTO, NewIngredientDTO
from app.modules.catalog.service.ingredients import (
    create_local_ingredient,
    delete_local_ingredient,
    update_local_ingredient,
)
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.infrastructure.models import Membership, User, Workspace
from app.modules.identity.service.dto import WorkspaceAccessDTO

Factory = async_sessionmaker[AsyncSession]
REMOVE_MEMBER = "DELETE FROM memberships WHERE user_id = :user"
CHANGE_ROLE = "UPDATE memberships SET role = 'member' WHERE user_id = :user"
DELETE_WORKSPACE = "DELETE FROM workspaces WHERE id = :workspace"
LOCK_WORKSPACE = "SELECT 1 FROM workspaces WHERE id = :workspace FOR NO KEY UPDATE"
HOLD_MEMBER = "SELECT 1 FROM memberships WHERE user_id = :user FOR KEY SHARE"
ADD_INGREDIENT = (
    "INSERT INTO ingredients (id, name, search_name, workspace_id)"
    " VALUES (gen_random_uuid(), 'соус', 'соус', :workspace)"
)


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


async def _has_to_wait(factory: Factory, statement: str, access: WorkspaceAccessDTO) -> bool:
    async with factory() as session:
        await session.execute(text("SET LOCAL lock_timeout = '200ms'"))
        query = text(statement)
        values = {"user": access.user_id, "workspace": access.workspace_id}
        try:
            await session.execute(query, {name: values[name] for name in query.compile().params})
        except DBAPIError as error:
            if "lock timeout" not in str(error):
                raise
            return True
        finally:
            await session.rollback()
    return False


@pytest.mark.parametrize(
    ("statement", "waits"),
    [(REMOVE_MEMBER, True), (CHANGE_ROLE, False), (HOLD_MEMBER, False), (LOCK_WORKSPACE, False)],
    ids=["removal", "role_change", "another_request", "workspace_lock"],
)
async def test_held_membership_stops_only_its_removal(
    factory: Factory, access: WorkspaceAccessDTO, statement: str, waits: bool
) -> None:
    async with factory() as session:
        held = await SqlWorkspaceGuard(session).hold_membership(access.workspace_id, access.user_id)

        assert held
        assert await _has_to_wait(factory, statement, access) is waits


@pytest.mark.parametrize(
    ("statement", "waits"),
    [(LOCK_WORKSPACE, True), (DELETE_WORKSPACE, True), (ADD_INGREDIENT, False)],
    ids=["another_lock", "deletion", "insert_of_a_child"],
)
async def test_locked_workspace_queues_locks_but_not_inserts(
    factory: Factory, access: WorkspaceAccessDTO, statement: str, waits: bool
) -> None:
    async with factory() as session:
        locked = await SqlWorkspaceGuard(session).lock_workspace(access.workspace_id)

        assert locked
        assert await _has_to_wait(factory, statement, access) is waits


async def test_guard_finds_neither_missing_workspaces_nor_strangers(
    factory: Factory, access: WorkspaceAccessDTO
) -> None:
    async with factory() as session:
        guard = SqlWorkspaceGuard(session)

        assert not await guard.lock_workspace(uuid.uuid7())
        assert not await guard.hold_membership(access.workspace_id, uuid.uuid7())
        assert not await guard.hold_membership(uuid.uuid7(), access.user_id)


class Gate:
    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self.opened = asyncio.Event()

    async def meet(self) -> None:
        self.reached.set()
        async with asyncio.timeout(5):
            await self.opened.wait()


class GatedIngredients(SqlIngredientRepository):
    def __init__(self, session: AsyncSession, gate: Gate) -> None:
        super().__init__(session)
        self._gate = gate

    async def create_local(self, *args: Any) -> uuid.UUID:
        await self._gate.meet()
        return await super().create_local(*args)

    async def update_local(
        self,
        ingredient_id: uuid.UUID,
        name: str,
        search_name: str,
        category_id: uuid.UUID | None,
        default_unit: Unit | None,
    ) -> IngredientDTO:
        await self._gate.meet()
        return await super().update_local(
            ingredient_id, name, search_name, category_id, default_unit
        )


class GatedUnitOfWork(SqlAlchemyCatalogUnitOfWork):
    def __init__(self, session_factory: Factory, gate: Gate) -> None:
        super().__init__(session_factory)
        self._gate = gate

    async def __aenter__(self) -> Self:
        await super().__aenter__()
        self.ingredients = GatedIngredients(self._session, self._gate)
        return self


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
    first: Callable[[SqlAlchemyCatalogUnitOfWork], Awaitable[IngredientDTO]],
    second: Callable[[SqlAlchemyCatalogUnitOfWork], Awaitable[IngredientDTO]],
) -> tuple[IngredientDTO, object]:
    gate = Gate()

    async def run_first() -> IngredientDTO:
        return await first(GatedUnitOfWork(factory, gate))

    async def run_second() -> IngredientDTO:
        return await second(SqlAlchemyCatalogUnitOfWork(factory))

    leading = asyncio.create_task(run_first())
    async with asyncio.timeout(5):
        await gate.reached.wait()
    following = asyncio.create_task(run_second())
    try:
        await _someone_waits_for_a_lock(factory)
    finally:
        gate.opened.set()
        outcomes = await asyncio.gather(leading, following, return_exceptions=True)
    assert isinstance(outcomes[0], IngredientDTO)
    return outcomes[0], outcomes[1]


async def _names(factory: Factory) -> list[str]:
    async with factory() as session:
        rows = await session.execute(
            text("SELECT name FROM ingredients WHERE workspace_id IS NOT NULL ORDER BY name")
        )
        return [row[0] for row in rows]


async def _create(
    uow: SqlAlchemyCatalogUnitOfWork, access: WorkspaceAccessDTO, name: str, quota: int = 300
) -> IngredientDTO:
    new = NewIngredientDTO(name=name, category_id=None, default_unit=None)
    return await create_local_ingredient(access, new, uow, FakeCatalogAudit(), quota)


async def test_simultaneous_creations_do_not_exceed_the_quota(
    factory: Factory, access: WorkspaceAccessDTO
) -> None:
    _, refused = await _second_waits_for_the_first(
        factory,
        lambda uow: _create(uow, access, "Кимчи", quota=1),
        lambda uow: _create(uow, access, "Соус", quota=1),
    )

    assert isinstance(refused, QuotaExceededError)
    assert await _names(factory) == ["Кимчи"]


async def test_simultaneous_creations_of_one_name_make_one_ingredient(
    factory: Factory, access: WorkspaceAccessDTO
) -> None:
    created, refused = await _second_waits_for_the_first(
        factory,
        lambda uow: _create(uow, access, "Кимчи"),
        lambda uow: _create(uow, access, "КИМЧИ"),
    )

    assert isinstance(refused, IngredientExistsError)
    assert refused.existing_id == created.id
    assert await _names(factory) == ["Кимчи"]


async def test_simultaneous_renames_to_one_name_are_a_conflict_and_not_a_crash(
    factory: Factory, access: WorkspaceAccessDTO
) -> None:
    kimchi = await _create(SqlAlchemyCatalogUnitOfWork(factory), access, "Кимчи")
    stew = await _create(SqlAlchemyCatalogUnitOfWork(factory), access, "Рагу")
    changes = IngredientChangesDTO(name="Блюдо")

    renamed, refused = await _second_waits_for_the_first(
        factory,
        lambda uow: update_local_ingredient(access, kimchi.id, changes, uow, FakeCatalogAudit()),
        lambda uow: update_local_ingredient(access, stew.id, changes, uow, FakeCatalogAudit()),
    )

    assert isinstance(refused, IngredientExistsError)
    assert refused.existing_id == renamed.id == kimchi.id
    assert await _names(factory) == ["Блюдо", "Рагу"]


@pytest.mark.parametrize(
    "statement", [REMOVE_MEMBER, DELETE_WORKSPACE], ids=["removed_member", "deleted_workspace"]
)
@pytest.mark.parametrize("action", ["create", "update", "delete"])
async def test_write_behind_a_lost_access_finds_no_workspace(
    factory: Factory, access: WorkspaceAccessDTO, statement: str, action: str
) -> None:
    kimchi = await _create(SqlAlchemyCatalogUnitOfWork(factory), access, "Кимчи")
    uow = SqlAlchemyCatalogUnitOfWork(factory)

    async def attempt() -> None:
        if action == "create":
            await _create(uow, access, "Соус")
        elif action == "update":
            changes = IngredientChangesDTO(name="Соус")
            await update_local_ingredient(access, kimchi.id, changes, uow, FakeCatalogAudit())
        else:
            await delete_local_ingredient(access, kimchi.id, uow, FakeCatalogAudit())

    async with factory() as session:
        query = text(statement)
        values = {"user": access.user_id, "workspace": access.workspace_id}
        await session.execute(query, {name: values[name] for name in query.compile().params})
        attempting = asyncio.create_task(attempt())
        try:
            await _someone_waits_for_a_lock(factory)
        finally:
            await session.commit()

    with pytest.raises(WorkspaceNotFoundError):
        async with asyncio.timeout(5):
            await attempting
    assert await _names(factory) == ([] if statement == DELETE_WORKSPACE else ["Кимчи"])
