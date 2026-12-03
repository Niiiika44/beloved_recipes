import asyncio
import contextlib
import hashlib
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any, Self

import pytest
from fakes import FakeAudit, FakeEvents, FakeLimiter
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.exceptions import QuotaExceededError
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.infrastructure.models import Invite, Membership, User, Workspace
from app.modules.identity.infrastructure.repositories.invites import SqlInviteRepository
from app.modules.identity.infrastructure.repositories.memberships import SqlMembershipRepository
from app.modules.identity.infrastructure.uow import SqlAlchemyUnitOfWork
from app.modules.identity.service.dto import (
    CreatedInviteDTO,
    InviteAuthorDTO,
    InviteDTO,
    InviteRecordDTO,
    WorkspaceAccessDTO,
)
from app.modules.identity.service.invites import create_invite
from app.modules.identity.service.ports.invite_repository import InviteRepository

WEEK = timedelta(days=7)


@pytest.fixture
async def session(migrated_schema: None) -> AsyncIterator[AsyncSession]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_session_factory()() as instance:
        yield instance
        await instance.rollback()
    await dispose_engine()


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


async def _workspace(session: AsyncSession, *members: User) -> Workspace:
    workspace = Workspace(name="Дом")
    session.add(workspace)
    await session.flush()
    for index, member in enumerate(members):
        role = WorkspaceRole.OWNER if index == 0 else WorkspaceRole.MEMBER
        session.add(Membership(user_id=member.id, workspace_id=workspace.id, role=role))
    await session.flush()
    return workspace


async def _now(session: AsyncSession) -> datetime:
    moment = await session.scalar(select(func.now()))
    assert isinstance(moment, datetime)
    return moment


async def _invite(
    session: AsyncSession,
    workspace: Workspace,
    author: User | None = None,
    **overrides: Any,
) -> Invite:
    now = await _now(session)
    values: dict[str, Any] = {
        "workspace_id": workspace.id,
        "created_by": author.id if author else None,
        "token_hash": uuid.uuid4().bytes * 2,
        "expires_at": now + WEEK,
    }
    invite = Invite(**(values | overrides))
    session.add(invite)
    await session.flush()
    return invite


def _statements(session: AsyncSession) -> list[str]:
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    event.listen(session.bind.sync_engine, "before_cursor_execute", record)
    return statements


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


async def test_create_stores_the_invite_and_returns_it_with_its_author(
    session: AsyncSession,
) -> None:
    author = await _user(session, nickname="anna")
    workspace = await _workspace(session, author)

    created = await SqlInviteRepository(session).create(
        workspace.id, author.id, _hash("secret"), WEEK
    )

    stored = await session.get(Invite, created.id)
    assert type(created) is InviteDTO
    assert stored is not None
    assert created == InviteDTO(
        id=stored.id,
        created_by=InviteAuthorDTO(nickname="anna", display_name=author.display_name),
        created_at=stored.created_at,
        expires_at=stored.expires_at,
    )
    assert stored.workspace_id == workspace.id
    assert stored.created_by == author.id
    assert stored.token_hash == _hash("secret")
    assert (stored.used_at, stored.used_by, stored.revoked_at) == (None, None, None)
    assert created.id.version == 7


async def test_create_takes_both_moments_from_the_database_clock(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    now = await _now(session)

    created = await SqlInviteRepository(session).create(
        workspace.id, author.id, _hash("secret"), WEEK
    )

    assert created.created_at == now
    assert created.expires_at == now + WEEK
    assert created.expires_at.tzinfo is not None


async def test_create_follows_the_given_lifetime(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)

    created = await SqlInviteRepository(session).create(
        workspace.id, author.id, _hash("secret"), timedelta(minutes=90)
    )

    assert created.expires_at - created.created_at == timedelta(minutes=90)


async def test_create_without_nickname_keeps_the_author_name(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)

    created = await SqlInviteRepository(session).create(
        workspace.id, author.id, _hash("secret"), WEEK
    )

    assert created.created_by == InviteAuthorDTO(nickname=None, display_name=author.display_name)


async def test_count_active_skips_used_revoked_expired_and_foreign(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    neighbour = await _workspace(session, await _user(session))
    now = await _now(session)
    await _invite(session, workspace, author)
    await _invite(session, workspace, author)
    await _invite(session, workspace, author, used_at=now, used_by=author.id)
    await _invite(session, workspace, author, revoked_at=now)
    await _invite(session, workspace, author, expires_at=now - timedelta(seconds=1))
    await _invite(session, neighbour)

    count = await SqlInviteRepository(session).count_active(workspace.id, now)

    assert count == 2


async def test_invite_expiring_at_the_given_moment_is_not_active(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    invite = await _invite(session, workspace, author)
    repository = SqlInviteRepository(session)

    at_expiry = await repository.count_active(workspace.id, invite.expires_at)
    just_before = await repository.count_active(
        workspace.id, invite.expires_at - timedelta(microseconds=1)
    )

    assert (at_expiry, just_before) == (0, 1)


async def test_active_invites_are_listed_newest_first(session: AsyncSession) -> None:
    author = await _user(session, nickname="anna")
    workspace = await _workspace(session, author)
    now = await _now(session)
    oldest = await _invite(session, workspace, author, created_at=now - timedelta(hours=2))
    newest = await _invite(session, workspace, author, created_at=now)
    middle = await _invite(session, workspace, author, created_at=now - timedelta(hours=1))

    found = await SqlInviteRepository(session).list_active(workspace.id, now, limit=11)

    assert [invite.id for invite in found] == [newest.id, middle.id, oldest.id]
    assert found[0] == InviteDTO(
        id=newest.id,
        created_by=InviteAuthorDTO(nickname="anna", display_name=author.display_name),
        created_at=now,
        expires_at=newest.expires_at,
    )


async def test_invites_created_together_are_ordered_by_id_descending(
    session: AsyncSession,
) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    now = await _now(session)
    invites = [await _invite(session, workspace, author, created_at=now) for _ in range(3)]

    found = await SqlInviteRepository(session).list_active(workspace.id, now, limit=11)

    assert [invite.id for invite in found] == sorted(
        (invite.id for invite in invites), reverse=True
    )


async def test_list_skips_used_revoked_expired_and_foreign(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    neighbour = await _workspace(session, await _user(session))
    now = await _now(session)
    active = await _invite(session, workspace, author)
    await _invite(session, workspace, author, used_at=now, used_by=author.id)
    await _invite(session, workspace, author, revoked_at=now)
    await _invite(session, workspace, author, expires_at=now)
    await _invite(session, neighbour)

    found = await SqlInviteRepository(session).list_active(workspace.id, now, limit=11)

    assert [invite.id for invite in found] == [active.id]


async def test_list_stops_at_the_limit(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    now = await _now(session)
    for hours in range(4):
        await _invite(session, workspace, author, created_at=now - timedelta(hours=hours))

    found = await SqlInviteRepository(session).list_active(workspace.id, now, limit=2)

    assert len(found) == 2


async def test_invite_of_a_deleted_author_has_no_author(session: AsyncSession) -> None:
    owner = await _user(session)
    author = await _user(session)
    workspace = await _workspace(session, owner, author)
    invite = await _invite(session, workspace, author)
    now = await _now(session)
    await session.execute(text("DELETE FROM users WHERE id = :id"), {"id": author.id})
    session.expunge_all()

    [found] = await SqlInviteRepository(session).list_active(workspace.id, now, limit=11)

    assert found.id == invite.id
    assert found.created_by is None


async def test_list_is_read_in_one_query(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    for _ in range(3):
        await _invite(session, workspace, author)
    now = await _now(session)
    session.expunge_all()
    statements = _statements(session)

    await SqlInviteRepository(session).list_active(workspace.id, now, limit=11)

    assert len(statements) == 1


async def test_record_carries_what_decides_the_status(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    now = await _now(session)
    invite = await _invite(session, workspace, author, used_at=now, used_by=author.id)

    record = await SqlInviteRepository(session).get_record_for_update(workspace.id, invite.id)

    assert record == InviteRecordDTO(
        id=invite.id, used_at=now, revoked_at=None, expires_at=invite.expires_at
    )
    assert type(record) is InviteRecordDTO


async def test_record_of_another_workspace_is_none(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    foreign = await _invite(session, await _workspace(session, await _user(session)))
    repository = SqlInviteRepository(session)

    assert await repository.get_record_for_update(workspace.id, foreign.id) is None
    assert await repository.get_record_for_update(workspace.id, uuid.uuid7()) is None


async def test_mark_revoked_stamps_the_database_time(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    invite = await _invite(session, workspace, author)
    other = await _invite(session, workspace, author)
    now = await _now(session)

    await SqlInviteRepository(session).mark_revoked(invite.id)

    rows = await session.execute(
        text("SELECT id, revoked_at, updated_at FROM invites WHERE id IN (:a, :b)"),
        {"a": invite.id, "b": other.id},
    )
    stamped = {row.id: (row.revoked_at, row.updated_at) for row in rows}
    assert stamped[invite.id] == (now, now)
    assert stamped[other.id][0] is None


async def test_members_are_counted_per_workspace(session: AsyncSession) -> None:
    workspace = await _workspace(session, *[await _user(session) for _ in range(3)])
    await _workspace(session, await _user(session), await _user(session))
    empty = Workspace(name="Пусто")
    session.add(empty)
    await session.flush()
    repository = SqlMembershipRepository(session)

    assert await repository.count(workspace.id) == 3
    assert await repository.count(empty.id) == 0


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


async def test_record_lock_makes_a_parallel_change_wait(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with committing_factory() as session:
        author = await _user(session)
        workspace = await _workspace(session, author)
        invite = await _invite(session, workspace, author)
        await session.commit()

    async with committing_factory() as holder:
        await SqlInviteRepository(holder).get_record_for_update(workspace.id, invite.id)
        finished = await _finishes_within(
            "UPDATE invites SET used_at = now() WHERE id = :id", {"id": invite.id}, 0.3
        )
        await holder.rollback()

    assert finished is False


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


class MeetingInvites:
    def __init__(self, inner: InviteRepository, rendezvous: Rendezvous) -> None:
        self._inner = inner
        self._rendezvous = rendezvous

    async def create(
        self, workspace_id: uuid.UUID, created_by: uuid.UUID, token_hash: bytes, ttl: timedelta
    ) -> InviteDTO:
        await self._rendezvous.meet()
        return await self._inner.create(workspace_id, created_by, token_hash, ttl)

    async def count_active(self, workspace_id: uuid.UUID, now: datetime) -> int:
        return await self._inner.count_active(workspace_id, now)

    async def list_active(
        self, workspace_id: uuid.UUID, now: datetime, limit: int
    ) -> list[InviteDTO]:
        return await self._inner.list_active(workspace_id, now, limit)

    async def get_record_for_update(
        self, workspace_id: uuid.UUID, invite_id: uuid.UUID
    ) -> InviteRecordDTO | None:
        return await self._inner.get_record_for_update(workspace_id, invite_id)

    async def mark_revoked(self, invite_id: uuid.UUID) -> None:
        await self._inner.mark_revoked(invite_id)


class MeetingUnitOfWork(SqlAlchemyUnitOfWork):
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], rendezvous: Rendezvous
    ) -> None:
        super().__init__(session_factory)
        self._rendezvous = rendezvous

    async def __aenter__(self) -> Self:
        await super().__aenter__()
        self.invites = MeetingInvites(self.invites, self._rendezvous)
        return self


async def test_two_creations_meeting_at_the_last_free_slot_make_one_invite(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with committing_factory() as session:
        first = await _user(session)
        second = await _user(session)
        workspace = await _workspace(session, first, second)
        for _ in range(9):
            await _invite(session, workspace, first)
        await session.commit()
        now = await _now(session)
    rendezvous = Rendezvous(parties=2, patience_seconds=0.5)

    async def attempt(member: User) -> CreatedInviteDTO:
        return await create_invite(
            WorkspaceAccessDTO(
                workspace_id=workspace.id, user_id=member.id, role=WorkspaceRole.MEMBER
            ),
            MeetingUnitOfWork(committing_factory, rendezvous),
            FakeLimiter(),
            FakeEvents(),
            FakeAudit(),
            "https://recipes.example.org",
            now,
        )

    outcomes = await asyncio.gather(attempt(first), attempt(second), return_exceptions=True)

    assert sorted(type(outcome).__name__ for outcome in outcomes) == [
        "CreatedInviteDTO",
        "QuotaExceededError",
    ]
    [refusal] = [outcome for outcome in outcomes if isinstance(outcome, QuotaExceededError)]
    assert (refusal.quota, refusal.limit) == ("invites", 10)
    async with committing_factory() as session:
        assert await session.scalar(select(func.count()).select_from(Invite)) == 10
