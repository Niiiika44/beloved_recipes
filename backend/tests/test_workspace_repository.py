import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, Self

import pytest
from fakes import FakeAudit, FakeEvents, FakeLimiter
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.modules.identity.domain.enums import WorkspaceRole, WorkspaceTheme
from app.modules.identity.infrastructure.models import Membership, User, Workspace
from app.modules.identity.infrastructure.repositories.memberships import SqlMembershipRepository
from app.modules.identity.infrastructure.repositories.users import SqlUserRepository
from app.modules.identity.infrastructure.repositories.workspaces import SqlWorkspaceRepository
from app.modules.identity.infrastructure.uow import SqlAlchemyUnitOfWork
from app.modules.identity.service.dto import (
    MembershipDTO,
    MyWorkspaceDTO,
    NewWorkspaceDTO,
    WorkspaceDTO,
)
from app.modules.identity.service.ports.membership_repository import MembershipRepository
from app.modules.identity.service.workspaces import create_workspace


@pytest.fixture
async def session(migrated_schema: None) -> AsyncIterator[AsyncSession]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_session_factory()() as instance:
        yield instance
        await instance.rollback()
    await dispose_engine()


async def _user(session: AsyncSession) -> User:
    suffix = uuid.uuid4().hex[:8]
    user = User(email=f"cook-{suffix}@example.com", display_name=f"Cook {suffix}")
    session.add(user)
    await session.flush()
    return user


async def _workspace_with(
    session: AsyncSession, member: User, role: WorkspaceRole, name: str = "Home kitchen"
) -> Workspace:
    workspace = Workspace(name=name)
    session.add(workspace)
    await session.flush()
    session.add(Membership(user_id=member.id, workspace_id=workspace.id, role=role))
    await session.flush()
    return workspace


def _count_statements(session: AsyncSession) -> list[str]:
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    event.listen(session.bind.sync_engine, "before_cursor_execute", record)
    return statements


async def _memberships(session: AsyncSession, workspace_id: uuid.UUID) -> list[tuple[Any, ...]]:
    rows = await session.execute(
        select(Membership.user_id, Membership.role)
        .where(Membership.workspace_id == workspace_id)
        .order_by(Membership.role)
    )
    return [tuple(row) for row in rows]


async def test_create_returns_the_stored_workspace(session: AsyncSession) -> None:
    created = await SqlWorkspaceRepository(session).create("Дом", WorkspaceTheme.PINK)

    stored = await session.get(Workspace, created.id)
    assert type(created) is WorkspaceDTO
    assert stored is not None
    assert created == WorkspaceDTO(
        id=stored.id, name="Дом", theme=WorkspaceTheme.PINK, created_at=stored.created_at
    )
    assert isinstance(created.theme, WorkspaceTheme)


async def test_create_takes_creation_time_from_the_database(session: AsyncSession) -> None:
    before = await session.scalar(select(func.now()))

    created = await SqlWorkspaceRepository(session).create("Дом", WorkspaceTheme.LIGHT)

    assert isinstance(before, datetime)
    assert created.created_at == before
    assert created.created_at.tzinfo is not None


async def test_create_stores_the_theme_value(session: AsyncSession) -> None:
    created = await SqlWorkspaceRepository(session).create("Дом", WorkspaceTheme.DARK)

    stored = await session.scalar(
        text("SELECT theme FROM workspaces WHERE id = :id"), {"id": created.id}
    )
    assert stored == "dark"


async def test_create_gives_every_workspace_its_own_uuid7(session: AsyncSession) -> None:
    repository = SqlWorkspaceRepository(session)

    first = await repository.create("Дом", WorkspaceTheme.LIGHT)
    second = await repository.create("Дом", WorkspaceTheme.LIGHT)

    assert first.id != second.id
    assert first.id.version == 7


async def test_add_inserts_the_membership(session: AsyncSession) -> None:
    user = await _user(session)
    workspace = await SqlWorkspaceRepository(session).create("Дом", WorkspaceTheme.LIGHT)

    added = await SqlMembershipRepository(session).add(workspace.id, user.id, WorkspaceRole.OWNER)

    assert added is True
    assert await _memberships(session, workspace.id) == [(user.id, WorkspaceRole.OWNER)]


async def test_add_for_user_already_in_a_workspace_is_refused(session: AsyncSession) -> None:
    user = await _user(session)
    first = await _workspace_with(session, user, WorkspaceRole.OWNER)
    second = await SqlWorkspaceRepository(session).create("Второй", WorkspaceTheme.LIGHT)

    added = await SqlMembershipRepository(session).add(second.id, user.id, WorkspaceRole.OWNER)

    assert added is False
    assert await _memberships(session, first.id) == [(user.id, WorkspaceRole.OWNER)]
    assert await _memberships(session, second.id) == []


async def test_refused_add_repeats_on_one_connection(session: AsyncSession) -> None:
    user = await _user(session)
    await _workspace_with(session, user, WorkspaceRole.OWNER)
    other = await SqlWorkspaceRepository(session).create("Второй", WorkspaceTheme.LIGHT)
    repository = SqlMembershipRepository(session)

    results = [await repository.add(other.id, user.id, WorkspaceRole.MEMBER) for _ in range(8)]

    assert results == [False] * 8


async def test_second_owner_of_one_workspace_is_stopped_by_the_index(
    session: AsyncSession,
) -> None:
    owner = await _user(session)
    workspace = await _workspace_with(session, owner, WorkspaceRole.OWNER)
    intruder = await _user(session)

    with pytest.raises(IntegrityError) as excinfo:
        await SqlMembershipRepository(session).add(workspace.id, intruder.id, WorkspaceRole.OWNER)

    assert "memberships_workspace_id_owner_key" in str(excinfo.value)


async def test_owner_and_members_share_a_workspace(session: AsyncSession) -> None:
    owner = await _user(session)
    workspace = await _workspace_with(session, owner, WorkspaceRole.OWNER)
    first = await _user(session)
    second = await _user(session)
    repository = SqlMembershipRepository(session)

    added = [
        await repository.add(workspace.id, first.id, WorkspaceRole.MEMBER),
        await repository.add(workspace.id, second.id, WorkspaceRole.MEMBER),
    ]

    assert added == [True, True]
    assert len(await _memberships(session, workspace.id)) == 3


async def test_user_without_workspace_has_no_membership(session: AsyncSession) -> None:
    user = await _user(session)

    assert await SqlMembershipRepository(session).get_by_user(user.id) is None


@pytest.mark.parametrize("role", list(WorkspaceRole))
async def test_membership_carries_workspace_and_role(
    session: AsyncSession, role: WorkspaceRole
) -> None:
    user = await _user(session)
    workspace = await _workspace_with(session, user, role, name="Sunday dinners")

    found = await SqlMembershipRepository(session).get_by_user(user.id)

    assert found == MembershipDTO(
        workspace_id=workspace.id, workspace_name="Sunday dinners", role=role
    )
    assert type(found) is MembershipDTO
    assert isinstance(found.role, WorkspaceRole)


async def test_membership_belongs_to_the_requested_user(session: AsyncSession) -> None:
    neighbour = await _user(session)
    await _workspace_with(session, neighbour, WorkspaceRole.OWNER, name="Neighbour")
    user = await _user(session)
    own = await _workspace_with(session, user, WorkspaceRole.OWNER, name="Own")

    found = await SqlMembershipRepository(session).get_by_user(user.id)

    assert found is not None
    assert found.workspace_id == own.id
    assert found.workspace_name == "Own"


async def test_member_sees_workspace_owned_by_someone_else(session: AsyncSession) -> None:
    owner = await _user(session)
    workspace = await _workspace_with(session, owner, WorkspaceRole.OWNER, name="Shared")
    member = await _user(session)
    session.add(Membership(user_id=member.id, workspace_id=workspace.id, role=WorkspaceRole.MEMBER))
    await session.flush()

    found = await SqlMembershipRepository(session).get_by_user(member.id)

    assert found == MembershipDTO(
        workspace_id=workspace.id, workspace_name="Shared", role=WorkspaceRole.MEMBER
    )


async def test_membership_is_read_in_one_query(session: AsyncSession) -> None:
    user = await _user(session)
    await _workspace_with(session, user, WorkspaceRole.MEMBER)
    session.expunge_all()
    statements = _count_statements(session)

    await SqlMembershipRepository(session).get_by_user(user.id)

    assert len(statements) == 1


async def test_repositories_never_commit(session: AsyncSession) -> None:
    user = await _user(session)
    workspace = await SqlWorkspaceRepository(session).create("Дом", WorkspaceTheme.LIGHT)
    memberships = SqlMembershipRepository(session)

    await memberships.add(workspace.id, user.id, WorkspaceRole.OWNER)
    await memberships.get_by_user(user.id)
    await session.rollback()

    assert await session.scalar(select(func.count()).select_from(Workspace)) == 0
    assert await session.scalar(select(func.count()).select_from(Membership)) == 0


class Rendezvous:
    def __init__(self, parties: int, patience_seconds: float) -> None:
        self._parties = parties
        self._patience_seconds = patience_seconds
        self._arrived = 0
        self._everyone = asyncio.Event()

    async def meet(self) -> None:
        self._arrived += 1
        if self._arrived >= self._parties:
            self._everyone.set()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(self._patience_seconds):
                await self._everyone.wait()


class MeetingMemberships:
    def __init__(self, inner: MembershipRepository, rendezvous: Rendezvous) -> None:
        self._inner = inner
        self._rendezvous = rendezvous

    async def add(self, workspace_id: uuid.UUID, user_id: uuid.UUID, role: WorkspaceRole) -> bool:
        await self._rendezvous.meet()
        return await self._inner.add(workspace_id, user_id, role)

    async def get_by_user(self, user_id: uuid.UUID) -> MembershipDTO | None:
        return await self._inner.get_by_user(user_id)


class MeetingUnitOfWork(SqlAlchemyUnitOfWork):
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], rendezvous: Rendezvous
    ) -> None:
        super().__init__(session_factory)
        self._rendezvous = rendezvous

    async def __aenter__(self) -> Self:
        await super().__aenter__()
        self.memberships = MeetingMemberships(self.memberships, self._rendezvous)
        return self


@pytest.fixture
async def committing_factory(
    migrated_schema: None,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    yield get_session_factory()

    async with get_engine().begin() as connection:
        await connection.execute(text("TRUNCATE users, workspaces, memberships, invites CASCADE"))
    await dispose_engine()


async def test_two_creations_meeting_at_the_insert_make_one_workspace(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with committing_factory() as session:
        user = await _user(session)
        await session.commit()
        user_dto = await SqlUserRepository(session).get(user.id)
    assert user_dto is not None
    rendezvous = Rendezvous(parties=2, patience_seconds=0.5)

    async def attempt() -> MyWorkspaceDTO:
        return await create_workspace(
            user_dto,
            NewWorkspaceDTO(name="Дом", theme=WorkspaceTheme.LIGHT),
            MeetingUnitOfWork(committing_factory, rendezvous),
            FakeLimiter(),
            FakeEvents(),
            FakeAudit(),
        )

    outcomes = await asyncio.gather(attempt(), attempt(), return_exceptions=True)

    assert sorted(type(outcome).__name__ for outcome in outcomes) == [
        "AlreadyInWorkspaceError",
        "MyWorkspaceDTO",
    ]
    async with committing_factory() as session:
        assert await session.scalar(select(func.count()).select_from(Workspace)) == 1
        assert await session.scalar(select(func.count()).select_from(Membership)) == 1
