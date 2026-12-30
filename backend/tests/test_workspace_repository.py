import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any, Self

import pytest
from fakes import FakeAudit, FakeEvents, FakeLimiter
from sqlalchemy import event, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.exceptions import WorkspaceNotFoundError
from app.modules.identity.domain.enums import WorkspaceRole, WorkspaceTheme
from app.modules.identity.domain.exceptions import (
    OwnerCannotLeaveError,
    WorkspaceOwnerOnlyError,
)
from app.modules.identity.infrastructure.models import Invite, Membership, User, Workspace
from app.modules.identity.infrastructure.repositories.deleted_workspaces import (
    SqlDeletedWorkspaceRepository,
)
from app.modules.identity.infrastructure.repositories.memberships import SqlMembershipRepository
from app.modules.identity.infrastructure.repositories.users import SqlUserRepository
from app.modules.identity.infrastructure.repositories.workspaces import SqlWorkspaceRepository
from app.modules.identity.infrastructure.uow import SqlAlchemyUnitOfWork
from app.modules.identity.service.dto import (
    MembershipDTO,
    MyWorkspaceDTO,
    NewWorkspaceDTO,
    WorkspaceAccessDTO,
    WorkspaceDTO,
    WorkspaceMemberDTO,
)
from app.modules.identity.service.invites import create_invite
from app.modules.identity.service.memberships import (
    leave_workspace,
    remove_member,
    transfer_ownership,
)
from app.modules.identity.service.ports.membership_repository import MembershipRepository
from app.modules.identity.service.workspace_access import resolve_access
from app.modules.identity.service.workspaces import create_workspace, delete_workspace


@pytest.fixture
async def session(migrated_schema: None) -> AsyncIterator[AsyncSession]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_session_factory()() as instance:
        yield instance
        await instance.rollback()
    await dispose_engine()


async def _user(session: AsyncSession, **overrides: Any) -> User:
    suffix = uuid.uuid4().hex[:8]
    values: dict[str, Any] = {
        "email": f"cook-{suffix}@example.com",
        "display_name": f"Cook {suffix}",
    }
    user = User(**(values | overrides))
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

    async def get_role(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> WorkspaceRole | None:
        return await self._inner.get_role(workspace_id, user_id)

    async def list_members(self, workspace_id: uuid.UUID, limit: int) -> list[WorkspaceMemberDTO]:
        return await self._inner.list_members(workspace_id, limit)

    async def count(self, workspace_id: uuid.UUID) -> int:
        return await self._inner.count(workspace_id)

    async def remove(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
        await self._inner.remove(workspace_id, user_id)

    async def set_role(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, role: WorkspaceRole
    ) -> None:
        await self._inner.set_role(workspace_id, user_id, role)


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
        await connection.execute(
            text("TRUNCATE users, workspaces, memberships, invites, deleted_workspaces CASCADE")
        )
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


JANUARY = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


async def _join_at(
    session: AsyncSession,
    user: User,
    workspace: Workspace,
    role: WorkspaceRole,
    joined_at: datetime,
) -> None:
    session.add(
        Membership(user_id=user.id, workspace_id=workspace.id, role=role, joined_at=joined_at)
    )
    await session.flush()


async def test_get_returns_the_workspace(session: AsyncSession) -> None:
    repository = SqlWorkspaceRepository(session)
    created = await repository.create("Дом", WorkspaceTheme.PINK)
    session.expunge_all()

    found = await repository.get(created.id)

    assert found == created
    assert type(found) is WorkspaceDTO


async def test_get_unknown_workspace_returns_none(session: AsyncSession) -> None:
    repository = SqlWorkspaceRepository(session)
    await repository.create("Дом", WorkspaceTheme.PINK)

    assert await repository.get(uuid.uuid7()) is None


async def test_get_refuses_a_theme_unknown_to_the_code(session: AsyncSession) -> None:
    repository = SqlWorkspaceRepository(session)
    created = await repository.create("Дом", WorkspaceTheme.PINK)
    await session.execute(
        text("UPDATE workspaces SET theme = 'neon' WHERE id = :id"), {"id": created.id}
    )
    session.expunge_all()

    with pytest.raises(ValueError, match="neon"):
        await repository.get(created.id)


@pytest.mark.parametrize("role", list(WorkspaceRole))
async def test_get_role_returns_the_members_role(
    session: AsyncSession, role: WorkspaceRole
) -> None:
    user = await _user(session)
    workspace = await _workspace_with(session, user, role)

    assert await SqlMembershipRepository(session).get_role(workspace.id, user.id) == role


async def test_get_role_in_another_workspace_is_none(session: AsyncSession) -> None:
    user = await _user(session)
    await _workspace_with(session, user, WorkspaceRole.OWNER)
    foreign = await _workspace_with(session, await _user(session), WorkspaceRole.OWNER)

    assert await SqlMembershipRepository(session).get_role(foreign.id, user.id) is None


async def test_get_role_of_user_without_workspace_is_none(session: AsyncSession) -> None:
    workspace = await _workspace_with(session, await _user(session), WorkspaceRole.OWNER)
    outsider = await _user(session)

    assert await SqlMembershipRepository(session).get_role(workspace.id, outsider.id) is None


async def test_members_carry_their_profile_and_role(session: AsyncSession) -> None:
    owner = await _user(session, nickname="anna", avatar_url="https://example.com/a.png")
    workspace = Workspace(name="Дом")
    session.add(workspace)
    await session.flush()
    await _join_at(session, owner, workspace, WorkspaceRole.OWNER, JANUARY)
    member = await _user(session)
    await _join_at(session, member, workspace, WorkspaceRole.MEMBER, JANUARY + timedelta(days=1))

    found = await SqlMembershipRepository(session).list_members(workspace.id, limit=11)

    assert found == [
        WorkspaceMemberDTO(
            user_id=owner.id,
            nickname="anna",
            display_name=owner.display_name,
            avatar_url="https://example.com/a.png",
            role=WorkspaceRole.OWNER,
            joined_at=JANUARY,
        ),
        WorkspaceMemberDTO(
            user_id=member.id,
            nickname=None,
            display_name=member.display_name,
            avatar_url=None,
            role=WorkspaceRole.MEMBER,
            joined_at=JANUARY + timedelta(days=1),
        ),
    ]


async def test_members_are_listed_in_the_order_they_joined(session: AsyncSession) -> None:
    workspace = Workspace(name="Дом")
    session.add(workspace)
    await session.flush()
    users = [await _user(session) for _ in range(3)]
    for user, day in zip(users, (2, 0, 1), strict=True):
        role = WorkspaceRole.OWNER if day == 0 else WorkspaceRole.MEMBER
        await _join_at(session, user, workspace, role, JANUARY + timedelta(days=day))

    found = await SqlMembershipRepository(session).list_members(workspace.id, limit=11)

    assert [member.user_id for member in found] == [users[1].id, users[2].id, users[0].id]


async def test_members_who_joined_together_are_ordered_by_id(session: AsyncSession) -> None:
    workspace = Workspace(name="Дом")
    session.add(workspace)
    await session.flush()
    users = [await _user(session) for _ in range(3)]
    for user in reversed(users):
        await _join_at(session, user, workspace, WorkspaceRole.MEMBER, JANUARY)

    found = await SqlMembershipRepository(session).list_members(workspace.id, limit=11)

    assert [member.user_id for member in found] == sorted(user.id for user in users)


async def test_members_list_stops_at_the_limit(session: AsyncSession) -> None:
    workspace = Workspace(name="Дом")
    session.add(workspace)
    await session.flush()
    users = [await _user(session) for _ in range(3)]
    for day, user in enumerate(users):
        await _join_at(
            session, user, workspace, WorkspaceRole.MEMBER, JANUARY + timedelta(days=day)
        )

    found = await SqlMembershipRepository(session).list_members(workspace.id, limit=2)

    assert [member.user_id for member in found] == [users[0].id, users[1].id]


async def test_members_of_other_workspaces_are_not_listed(session: AsyncSession) -> None:
    own = await _workspace_with(session, await _user(session), WorkspaceRole.OWNER)
    await _workspace_with(session, await _user(session), WorkspaceRole.OWNER)

    found = await SqlMembershipRepository(session).list_members(own.id, limit=11)

    assert len(found) == 1


async def test_members_are_read_in_one_query(session: AsyncSession) -> None:
    workspace = await _workspace_with(session, await _user(session), WorkspaceRole.OWNER)
    session.expunge_all()
    statements = _count_statements(session)

    await SqlMembershipRepository(session).list_members(workspace.id, limit=11)

    assert len(statements) == 1


async def _committed_workspace(
    factory: async_sessionmaker[AsyncSession], name: str = "Дом"
) -> WorkspaceDTO:
    async with factory() as session:
        created = await SqlWorkspaceRepository(session).create(name, WorkspaceTheme.DARK)
        await session.commit()
    return created


async def _finishes_within(statement: str, params: dict[str, Any], seconds: float) -> bool:
    async with get_session_factory()() as other:
        try:
            async with asyncio.timeout(seconds):
                await other.execute(text(statement), params)
        except TimeoutError:
            await other.rollback()
            return False
        await other.rollback()
        return True


async def test_lock_reports_whether_the_workspace_exists(session: AsyncSession) -> None:
    created = await SqlWorkspaceRepository(session).create("Дом", WorkspaceTheme.LIGHT)
    repository = SqlWorkspaceRepository(session)

    assert await repository.lock(created.id) is True
    assert await repository.lock(uuid.uuid7()) is False


async def test_lock_makes_workspace_deletion_wait(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    created = await _committed_workspace(committing_factory)

    async with committing_factory() as holder:
        await SqlWorkspaceRepository(holder).lock(created.id)
        finished = await _finishes_within(
            "DELETE FROM workspaces WHERE id = :id", {"id": created.id}, 0.3
        )
        await holder.rollback()

    assert finished is False
    assert await _finishes_within("DELETE FROM workspaces WHERE id = :id", {"id": created.id}, 2)


async def test_lock_lets_rows_referencing_the_workspace_be_inserted(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    created = await _committed_workspace(committing_factory)
    async with committing_factory() as session:
        user = await _user(session)
        await session.commit()

    async with committing_factory() as holder:
        await SqlWorkspaceRepository(holder).lock(created.id)
        finished = await _finishes_within(
            "INSERT INTO memberships (user_id, workspace_id, role) VALUES (:user, :ws, 'member')",
            {"user": user.id, "ws": created.id},
            0.3,
        )
        await holder.rollback()

    assert finished is True


async def test_update_changes_only_the_given_name(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    created = await _committed_workspace(committing_factory)

    async with committing_factory() as session:
        updated = await SqlWorkspaceRepository(session).update(created.id, "Кухня", None)
        await session.commit()

    assert updated == WorkspaceDTO(
        id=created.id, name="Кухня", theme=WorkspaceTheme.DARK, created_at=created.created_at
    )


async def test_update_changes_only_the_given_theme(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    created = await _committed_workspace(committing_factory)

    async with committing_factory() as session:
        updated = await SqlWorkspaceRepository(session).update(
            created.id, None, WorkspaceTheme.PINK
        )
        await session.commit()
        stored = await session.scalar(
            text("SELECT theme FROM workspaces WHERE id = :id"), {"id": created.id}
        )

    assert updated is not None
    assert (updated.name, updated.theme) == ("Дом", WorkspaceTheme.PINK)
    assert stored == "pink"


async def test_update_moves_updated_at(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    created = await _committed_workspace(committing_factory)

    async with committing_factory() as session:
        await SqlWorkspaceRepository(session).update(created.id, "Кухня", None)
        await session.commit()
        updated_at = await session.scalar(
            text("SELECT updated_at FROM workspaces WHERE id = :id"), {"id": created.id}
        )

    assert updated_at > created.created_at


async def test_update_of_missing_workspace_returns_none(session: AsyncSession) -> None:
    assert await SqlWorkspaceRepository(session).update(uuid.uuid7(), "Кухня", None) is None


def _set_clause(statements: list[str]) -> str:
    [statement] = [item for item in statements if item.startswith("UPDATE workspaces")]
    return statement.split(" WHERE ")[0]


@pytest.mark.parametrize(
    ("name", "theme", "written", "untouched"),
    [
        ("Кухня", None, "name", "theme"),
        (None, WorkspaceTheme.PINK, "theme", "name"),
    ],
    ids=["name_only", "theme_only"],
)
async def test_update_writes_only_the_given_field(
    session: AsyncSession,
    name: str | None,
    theme: WorkspaceTheme | None,
    written: str,
    untouched: str,
) -> None:
    created = await SqlWorkspaceRepository(session).create("Дом", WorkspaceTheme.DARK)
    statements = _count_statements(session)

    await SqlWorkspaceRepository(session).update(created.id, name, theme)

    set_clause = _set_clause(statements)
    assert f"{written}=" in set_clause
    assert f"{untouched}=" not in set_clause
    assert "updated_at=" in set_clause


async def test_remove_deletes_only_the_given_membership(session: AsyncSession) -> None:
    owner = await _user(session)
    member = await _user(session)
    workspace = await _workspace_with(session, owner, WorkspaceRole.OWNER)
    session.add(Membership(user_id=member.id, workspace_id=workspace.id, role=WorkspaceRole.MEMBER))
    await session.flush()

    await SqlMembershipRepository(session).remove(workspace.id, member.id)

    assert await _memberships(session, workspace.id) == [(owner.id, WorkspaceRole.OWNER)]


async def test_remove_keeps_the_membership_in_another_workspace(session: AsyncSession) -> None:
    member = await _user(session)
    home = await _workspace_with(session, member, WorkspaceRole.MEMBER)
    foreign = await _workspace_with(session, await _user(session), WorkspaceRole.OWNER)
    memberships = SqlMembershipRepository(session)

    await memberships.remove(foreign.id, member.id)

    assert await memberships.get_role(home.id, member.id) == WorkspaceRole.MEMBER


async def _owner_and_member(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[uuid.UUID, User, User]:
    async with factory() as session:
        owner = await _user(session)
        member = await _user(session)
        workspace = await _workspace_with(session, owner, WorkspaceRole.OWNER)
        session.add(
            Membership(user_id=member.id, workspace_id=workspace.id, role=WorkspaceRole.MEMBER)
        )
        await session.commit()
    return workspace.id, owner, member


async def _access(
    factory: async_sessionmaker[AsyncSession], workspace_id: uuid.UUID, user: User
) -> WorkspaceAccessDTO:
    async with factory() as session:
        found = await SqlUserRepository(session).get(user.id)
    assert found is not None
    return await resolve_access(found, workspace_id, SqlAlchemyUnitOfWork(factory))


async def _hand_over(
    factory: async_sessionmaker[AsyncSession], owner: User, successor: User
) -> None:
    async with factory() as session:
        await session.execute(
            update(Membership)
            .where(Membership.user_id == owner.id)
            .values(role=WorkspaceRole.MEMBER)
        )
        await session.execute(
            update(Membership)
            .where(Membership.user_id == successor.id)
            .values(role=WorkspaceRole.OWNER)
        )
        await session.commit()


async def _leave(factory: async_sessionmaker[AsyncSession], access: WorkspaceAccessDTO) -> None:
    await leave_workspace(access, SqlAlchemyUnitOfWork(factory), FakeAudit(), datetime.now(UTC))


async def _roles(
    factory: async_sessionmaker[AsyncSession], workspace_id: uuid.UUID
) -> set[tuple[Any, ...]]:
    async with factory() as session:
        return set(await _memberships(session, workspace_id))


async def test_member_who_became_owner_after_the_access_check_cannot_leave(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    workspace_id, owner, member = await _owner_and_member(committing_factory)
    access = await _access(committing_factory, workspace_id, member)
    await _hand_over(committing_factory, owner, member)

    with pytest.raises(OwnerCannotLeaveError):
        await _leave(committing_factory, access)

    assert access.role == WorkspaceRole.MEMBER
    assert await _roles(committing_factory, workspace_id) == {
        (owner.id, WorkspaceRole.MEMBER),
        (member.id, WorkspaceRole.OWNER),
    }


async def test_owner_who_handed_over_after_the_access_check_may_leave(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    workspace_id, owner, member = await _owner_and_member(committing_factory)
    access = await _access(committing_factory, workspace_id, owner)
    await _hand_over(committing_factory, owner, member)

    await _leave(committing_factory, access)

    assert access.role == WorkspaceRole.OWNER
    assert await _roles(committing_factory, workspace_id) == {(member.id, WorkspaceRole.OWNER)}


async def test_set_role_changes_only_the_given_membership(session: AsyncSession) -> None:
    owner = await _user(session)
    member = await _user(session)
    guest = await _user(session)
    workspace = await _workspace_with(session, owner, WorkspaceRole.OWNER)
    for user in (member, guest):
        session.add(
            Membership(user_id=user.id, workspace_id=workspace.id, role=WorkspaceRole.MEMBER)
        )
    await session.flush()
    memberships = SqlMembershipRepository(session)

    await memberships.set_role(workspace.id, owner.id, WorkspaceRole.MEMBER)
    await memberships.set_role(workspace.id, member.id, WorkspaceRole.OWNER)

    assert set(await _memberships(session, workspace.id)) == {
        (owner.id, WorkspaceRole.MEMBER),
        (member.id, WorkspaceRole.OWNER),
        (guest.id, WorkspaceRole.MEMBER),
    }


async def test_set_role_keeps_the_membership_in_another_workspace(session: AsyncSession) -> None:
    member = await _user(session)
    home = await _workspace_with(session, member, WorkspaceRole.MEMBER)
    foreign = await _workspace_with(session, await _user(session), WorkspaceRole.MEMBER)
    memberships = SqlMembershipRepository(session)

    await memberships.set_role(foreign.id, member.id, WorkspaceRole.OWNER)

    assert await memberships.get_role(home.id, member.id) == WorkspaceRole.MEMBER


async def test_promoting_before_demoting_is_stopped_by_the_one_owner_index(
    session: AsyncSession,
) -> None:
    owner = await _user(session)
    member = await _user(session)
    workspace = await _workspace_with(session, owner, WorkspaceRole.OWNER)
    session.add(Membership(user_id=member.id, workspace_id=workspace.id, role=WorkspaceRole.MEMBER))
    await session.flush()

    with pytest.raises(IntegrityError) as excinfo:
        await SqlMembershipRepository(session).set_role(
            workspace.id, member.id, WorkspaceRole.OWNER
        )

    assert "memberships_workspace_id_owner_key" in str(excinfo.value)


async def _kitchen(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[uuid.UUID, User, User, User]:
    async with factory() as session:
        owner = await _user(session)
        member = await _user(session)
        guest = await _user(session)
        workspace = await _workspace_with(session, owner, WorkspaceRole.OWNER)
        for user in (member, guest):
            session.add(
                Membership(user_id=user.id, workspace_id=workspace.id, role=WorkspaceRole.MEMBER)
            )
        await session.commit()
    return workspace.id, owner, member, guest


async def _transfer(
    factory: async_sessionmaker[AsyncSession], access: WorkspaceAccessDTO, successor: User
) -> MyWorkspaceDTO:
    return await transfer_ownership(
        access, successor.id, SqlAlchemyUnitOfWork(factory), FakeAudit()
    )


async def test_owner_who_handed_over_after_the_access_check_cannot_remove(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    workspace_id, owner, member, guest = await _kitchen(committing_factory)
    access = await _access(committing_factory, workspace_id, owner)
    await _transfer(committing_factory, access, guest)

    with pytest.raises(WorkspaceOwnerOnlyError):
        await remove_member(
            access,
            member.id,
            SqlAlchemyUnitOfWork(committing_factory),
            FakeAudit(),
            datetime.now(UTC),
        )

    assert access.role == WorkspaceRole.OWNER
    assert await _roles(committing_factory, workspace_id) == {
        (owner.id, WorkspaceRole.MEMBER),
        (member.id, WorkspaceRole.MEMBER),
        (guest.id, WorkspaceRole.OWNER),
    }


async def test_owner_who_handed_over_cannot_hand_over_again_with_the_old_access(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    workspace_id, owner, member, guest = await _kitchen(committing_factory)
    access = await _access(committing_factory, workspace_id, owner)
    await _transfer(committing_factory, access, guest)

    with pytest.raises(WorkspaceOwnerOnlyError):
        await _transfer(committing_factory, access, member)

    assert await _roles(committing_factory, workspace_id) == {
        (owner.id, WorkspaceRole.MEMBER),
        (member.id, WorkspaceRole.MEMBER),
        (guest.id, WorkspaceRole.OWNER),
    }


class RoleChangeMeetingMemberships(SqlMembershipRepository):
    def __init__(self, session: AsyncSession, rendezvous: Rendezvous) -> None:
        super().__init__(session)
        self._rendezvous = rendezvous

    async def set_role(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, role: WorkspaceRole
    ) -> None:
        await self._rendezvous.meet()
        await super().set_role(workspace_id, user_id, role)


class RoleChangeMeetingUnitOfWork(SqlAlchemyUnitOfWork):
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], rendezvous: Rendezvous
    ) -> None:
        super().__init__(session_factory)
        self._rendezvous = rendezvous

    async def __aenter__(self) -> Self:
        await super().__aenter__()
        self.memberships = RoleChangeMeetingMemberships(self._session, self._rendezvous)
        return self


async def test_two_transfers_by_one_owner_meeting_at_the_role_change_leave_one_owner(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    workspace_id, owner, member, guest = await _kitchen(committing_factory)
    access = await _access(committing_factory, workspace_id, owner)
    rendezvous = Rendezvous(parties=2, patience_seconds=0.5)
    successors = [member, guest]

    async def attempt(successor: User) -> MyWorkspaceDTO:
        return await transfer_ownership(
            access,
            successor.id,
            RoleChangeMeetingUnitOfWork(committing_factory, rendezvous),
            FakeAudit(),
        )

    outcomes = await asyncio.gather(
        *(attempt(successor) for successor in successors), return_exceptions=True
    )

    assert sorted(type(outcome).__name__ for outcome in outcomes) == [
        "MyWorkspaceDTO",
        "WorkspaceOwnerOnlyError",
    ]
    winner = next(
        successor
        for successor, outcome in zip(successors, outcomes, strict=True)
        if isinstance(outcome, MyWorkspaceDTO)
    )
    assert await _roles(committing_factory, workspace_id) == {
        (owner.id, WorkspaceRole.MEMBER),
        *(
            (successor.id, WorkspaceRole.OWNER if successor is winner else WorkspaceRole.MEMBER)
            for successor in successors
        ),
    }


async def _invite_into(session: AsyncSession, workspace_id: uuid.UUID, author: User) -> Invite:
    invite = Invite(
        workspace_id=workspace_id,
        created_by=author.id,
        token_hash=uuid.uuid4().bytes * 2,
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    session.add(invite)
    await session.flush()
    return invite


async def _contents(session: AsyncSession, workspace_id: uuid.UUID) -> tuple[int | None, ...]:
    return (
        await session.scalar(
            select(func.count()).select_from(Workspace).where(Workspace.id == workspace_id)
        ),
        await session.scalar(
            select(func.count())
            .select_from(Membership)
            .where(Membership.workspace_id == workspace_id)
        ),
        await session.scalar(
            select(func.count()).select_from(Invite).where(Invite.workspace_id == workspace_id)
        ),
    )


async def _contents_of(
    factory: async_sessionmaker[AsyncSession], workspace_id: uuid.UUID
) -> tuple[int | None, ...]:
    async with factory() as session:
        return await _contents(session, workspace_id)


async def _someone_waits_for_a_lock(factory: async_sessionmaker[AsyncSession]) -> None:
    async with asyncio.timeout(5):
        while True:
            async with factory() as observer:
                waiting = await observer.scalar(
                    text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")
                )
            if waiting:
                return
            await asyncio.sleep(0.01)


async def _delete(factory: async_sessionmaker[AsyncSession], access: WorkspaceAccessDTO) -> None:
    await delete_workspace(access, SqlAlchemyUnitOfWork(factory), FakeAudit())


async def test_delete_removes_the_workspace_with_its_members_and_invites(
    session: AsyncSession,
) -> None:
    owner = await _user(session)
    member = await _user(session)
    workspace = await _workspace_with(session, owner, WorkspaceRole.OWNER)
    session.add(Membership(user_id=member.id, workspace_id=workspace.id, role=WorkspaceRole.MEMBER))
    await _invite_into(session, workspace.id, member)
    neighbour_owner = await _user(session)
    neighbour = await _workspace_with(session, neighbour_owner, WorkspaceRole.OWNER)
    await _invite_into(session, neighbour.id, neighbour_owner)

    await SqlWorkspaceRepository(session).delete(workspace.id)

    assert await _contents(session, workspace.id) == (0, 0, 0)
    assert await _contents(session, neighbour.id) == (1, 1, 1)


async def test_deletion_waits_for_a_transaction_adding_to_the_workspace_and_removes_its_rows(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    workspace_id, owner, member, _ = await _kitchen(committing_factory)
    access = await _access(committing_factory, workspace_id, owner)

    async with committing_factory() as holder:
        await SqlWorkspaceRepository(holder).lock(workspace_id)
        await holder.execute(
            select(Membership.user_id)
            .where(Membership.user_id == member.id)
            .with_for_update(read=True, key_share=True)
        )
        await _invite_into(holder, workspace_id, member)
        deleting = asyncio.create_task(_delete(committing_factory, access))
        await _someone_waits_for_a_lock(committing_factory)
        waited = not deleting.done()
        await holder.commit()
    async with asyncio.timeout(5):
        await deleting

    assert waited
    assert await _contents_of(committing_factory, workspace_id) == (0, 0, 0)


async def test_owner_who_handed_over_after_the_access_check_cannot_delete(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    workspace_id, owner, _, guest = await _kitchen(committing_factory)
    access = await _access(committing_factory, workspace_id, owner)
    await _transfer(committing_factory, access, guest)

    with pytest.raises(WorkspaceOwnerOnlyError):
        await _delete(committing_factory, access)

    assert await _contents_of(committing_factory, workspace_id) == (1, 3, 0)


class Gate(Rendezvous):
    def __init__(self, patience_seconds: float) -> None:
        super().__init__(parties=1, patience_seconds=patience_seconds)
        self.reached = asyncio.Event()
        self.opened = asyncio.Event()

    async def meet(self) -> None:
        self.reached.set()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(self._patience_seconds):
                await self.opened.wait()


async def test_deletion_waiting_behind_a_transfer_sees_the_new_role(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    workspace_id, owner, member, guest = await _kitchen(committing_factory)
    access = await _access(committing_factory, workspace_id, owner)
    gate = Gate(patience_seconds=5)
    transferring = asyncio.create_task(
        transfer_ownership(
            access, guest.id, RoleChangeMeetingUnitOfWork(committing_factory, gate), FakeAudit()
        )
    )
    async with asyncio.timeout(5):
        await gate.reached.wait()

    deleting = asyncio.create_task(_delete(committing_factory, access))
    try:
        await _someone_waits_for_a_lock(committing_factory)
    finally:
        gate.opened.set()
    await transferring

    with pytest.raises(WorkspaceOwnerOnlyError):
        async with asyncio.timeout(5):
            await deleting
    assert await _contents_of(committing_factory, workspace_id) == (1, 3, 0)
    assert await _roles(committing_factory, workspace_id) == {
        (owner.id, WorkspaceRole.MEMBER),
        (member.id, WorkspaceRole.MEMBER),
        (guest.id, WorkspaceRole.OWNER),
    }


class GatedWorkspaces(SqlWorkspaceRepository):
    def __init__(self, session: AsyncSession, gate: Gate) -> None:
        super().__init__(session)
        self._gate = gate

    async def delete(self, workspace_id: uuid.UUID) -> None:
        await self._gate.meet()
        await super().delete(workspace_id)


class FailingCommitUnitOfWork(SqlAlchemyUnitOfWork):
    async def commit(self) -> None:
        raise ConnectionError("lost before the commit")


async def _living_and_noted(
    factory: async_sessionmaker[AsyncSession], workspace_id: uuid.UUID
) -> tuple[bool, bool]:
    async with factory() as session:
        living = await SqlWorkspaceRepository(session).find([workspace_id])
        noted = await SqlDeletedWorkspaceRepository(session).find([workspace_id])
    return bool(living), bool(noted)


async def test_deletion_and_its_note_are_saved_only_together(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    workspace_id, owner, _, _ = await _kitchen(committing_factory)
    access = await _access(committing_factory, workspace_id, owner)

    with pytest.raises(ConnectionError):
        await delete_workspace(access, FailingCommitUnitOfWork(committing_factory), FakeAudit())
    assert await _living_and_noted(committing_factory, workspace_id) == (True, False)

    await delete_workspace(access, SqlAlchemyUnitOfWork(committing_factory), FakeAudit())
    assert await _living_and_noted(committing_factory, workspace_id) == (False, True)


class GatedDeletionUnitOfWork(SqlAlchemyUnitOfWork):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession], gate: Gate) -> None:
        super().__init__(session_factory)
        self._gate = gate

    async def __aenter__(self) -> Self:
        await super().__aenter__()
        self.workspaces = GatedWorkspaces(self._session, self._gate)
        return self


async def _behind_a_deletion(
    factory: async_sessionmaker[AsyncSession],
    owner_access: WorkspaceAccessDTO,
    attempt: Callable[[], Coroutine[Any, Any, object]],
) -> object:
    gate = Gate(patience_seconds=5)
    deleting = asyncio.create_task(
        delete_workspace(owner_access, GatedDeletionUnitOfWork(factory, gate), FakeAudit())
    )
    async with asyncio.timeout(5):
        await gate.reached.wait()
    attempting = asyncio.create_task(attempt())
    try:
        await _someone_waits_for_a_lock(factory)
    finally:
        gate.opened.set()
    await deleting
    outcomes = await asyncio.gather(attempting, return_exceptions=True)
    return outcomes[0]


async def test_invite_created_behind_a_deletion_finds_no_workspace(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    workspace_id, owner, member, _ = await _kitchen(committing_factory)
    owner_access = await _access(committing_factory, workspace_id, owner)
    member_access = await _access(committing_factory, workspace_id, member)

    outcome = await _behind_a_deletion(
        committing_factory,
        owner_access,
        lambda: create_invite(
            member_access,
            SqlAlchemyUnitOfWork(committing_factory),
            FakeLimiter(),
            FakeEvents(),
            FakeAudit(),
            "https://recipes.example.org",
            datetime.now(UTC),
        ),
    )

    assert isinstance(outcome, WorkspaceNotFoundError)
    assert await _contents_of(committing_factory, workspace_id) == (0, 0, 0)


async def test_leaving_behind_a_deletion_finds_no_workspace(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    workspace_id, owner, member, _ = await _kitchen(committing_factory)
    owner_access = await _access(committing_factory, workspace_id, owner)
    member_access = await _access(committing_factory, workspace_id, member)

    outcome = await _behind_a_deletion(
        committing_factory,
        owner_access,
        lambda: leave_workspace(
            member_access, SqlAlchemyUnitOfWork(committing_factory), FakeAudit(), datetime.now(UTC)
        ),
    )

    assert isinstance(outcome, WorkspaceNotFoundError)
    assert await _contents_of(committing_factory, workspace_id) == (0, 0, 0)
