import asyncio
import contextlib
import hashlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, Self

import pytest
from fakes import FakeAudit, FakeEvents, FakeLimiter
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.exceptions import QuotaExceededError
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.domain.exceptions import InviteNotFoundError, InviteRevokedError
from app.modules.identity.domain.invites import new_invite_token
from app.modules.identity.infrastructure.models import Invite, Membership, User, Workspace
from app.modules.identity.infrastructure.repositories.invites import SqlInviteRepository
from app.modules.identity.infrastructure.repositories.memberships import SqlMembershipRepository
from app.modules.identity.infrastructure.repositories.users import SqlUserRepository
from app.modules.identity.infrastructure.repositories.workspaces import SqlWorkspaceRepository
from app.modules.identity.infrastructure.uow import SqlAlchemyUnitOfWork
from app.modules.identity.service.dto import (
    CreatedInviteDTO,
    InviteAuthorDTO,
    InviteDTO,
    InvitePreviewDTO,
    InviteRecordDTO,
    InviteRedemptionDTO,
    MembershipDTO,
    MyWorkspaceDTO,
    WorkspaceAccessDTO,
    WorkspaceMemberDTO,
)
from app.modules.identity.service.invites import accept_invite, create_invite
from app.modules.identity.service.memberships import leave_workspace
from app.modules.identity.service.ports.invite_repository import InviteRepository
from app.modules.identity.service.ports.membership_repository import MembershipRepository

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
        id=invite.id,
        workspace_id=workspace.id,
        used_at=now,
        revoked_at=None,
        expires_at=invite.expires_at,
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

    async def find_by_token_hash(self, token_hash: bytes) -> InviteRecordDTO | None:
        return await self._inner.find_by_token_hash(token_hash)

    async def get_preview(self, invite_id: uuid.UUID) -> InvitePreviewDTO | None:
        return await self._inner.get_preview(invite_id)

    async def mark_used(self, invite_id: uuid.UUID, user_id: uuid.UUID) -> None:
        await self._inner.mark_used(invite_id, user_id)

    async def purge(self, older_than: timedelta) -> None:
        await self._inner.purge(older_than)

    async def revoke_created_by(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, now: datetime
    ) -> list[uuid.UUID]:
        return await self._inner.revoke_created_by(workspace_id, user_id, now)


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


async def test_preview_shows_the_workspace_its_size_the_inviter_and_the_deadline(
    session: AsyncSession,
) -> None:
    author = await _user(session, nickname="anna")
    workspace = await _workspace(session, author, await _user(session), await _user(session))
    invite = await _invite(session, workspace, author)

    preview = await SqlInviteRepository(session).get_preview(invite.id)

    assert preview == InvitePreviewDTO(
        workspace_name="Дом",
        member_count=3,
        inviter=InviteAuthorDTO(nickname="anna", display_name=author.display_name),
        expires_at=invite.expires_at,
    )
    assert type(preview) is InvitePreviewDTO


async def test_preview_counts_only_members_of_the_invited_workspace(
    session: AsyncSession,
) -> None:
    author = await _user(session)
    small = await _workspace(session, author)
    await _workspace(session, *[await _user(session) for _ in range(4)])
    invite = await _invite(session, small, author)

    preview = await SqlInviteRepository(session).get_preview(invite.id)

    assert preview is not None
    assert preview.member_count == 1


async def test_preview_of_an_invite_by_a_deleted_author_has_no_inviter(
    session: AsyncSession,
) -> None:
    owner = await _user(session)
    author = await _user(session)
    workspace = await _workspace(session, owner, author)
    invite = await _invite(session, workspace, author)
    await session.execute(text("DELETE FROM users WHERE id = :id"), {"id": author.id})
    session.expunge_all()

    preview = await SqlInviteRepository(session).get_preview(invite.id)

    assert preview is not None
    assert preview.inviter is None
    assert preview.member_count == 1


async def test_preview_does_not_judge_the_invite(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    now = await _now(session)
    invite = await _invite(
        session, workspace, author, used_at=now, revoked_at=now, expires_at=now - WEEK
    )

    preview = await SqlInviteRepository(session).get_preview(invite.id)

    assert preview is not None
    assert preview.expires_at == now - WEEK


async def test_preview_of_an_unknown_invite_is_none(session: AsyncSession) -> None:
    author = await _user(session)
    await _invite(session, await _workspace(session, author), author)

    assert await SqlInviteRepository(session).get_preview(uuid.uuid7()) is None


async def test_preview_is_read_in_one_query(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author, await _user(session))
    invite = await _invite(session, workspace, author)
    session.expunge_all()
    statements = _statements(session)

    await SqlInviteRepository(session).get_preview(invite.id)

    assert len(statements) == 1


async def test_token_hash_finds_the_record_with_its_workspace(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    now = await _now(session)
    invite = await _invite(
        session, workspace, author, token_hash=_hash("token"), used_at=now, used_by=author.id
    )

    record = await SqlInviteRepository(session).find_by_token_hash(_hash("token"))

    assert record == InviteRecordDTO(
        id=invite.id,
        workspace_id=workspace.id,
        used_at=now,
        revoked_at=None,
        expires_at=invite.expires_at,
    )
    assert type(record) is InviteRecordDTO


async def test_unknown_token_hash_finds_nothing(session: AsyncSession) -> None:
    author = await _user(session)
    await _invite(session, await _workspace(session, author), author, token_hash=_hash("token"))

    assert await SqlInviteRepository(session).find_by_token_hash(_hash("other")) is None


async def test_lookup_by_token_takes_no_lock(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with committing_factory() as session:
        author = await _user(session)
        invite = await _invite(
            session, await _workspace(session, author), author, token_hash=_hash("token")
        )
        await session.commit()

    async with committing_factory() as reader:
        await SqlInviteRepository(reader).find_by_token_hash(_hash("token"))
        finished = await _finishes_within(
            "UPDATE invites SET revoked_at = now() WHERE id = :id", {"id": invite.id}, 2
        )
        await reader.rollback()

    assert finished is True


async def test_mark_used_stamps_the_user_and_the_database_time(session: AsyncSession) -> None:
    author = await _user(session)
    guest = await _user(session)
    workspace = await _workspace(session, author)
    invite = await _invite(session, workspace, author)
    other = await _invite(session, workspace, author)
    now = await _now(session)

    await SqlInviteRepository(session).mark_used(invite.id, guest.id)

    rows = await session.execute(
        text("SELECT id, used_at, used_by, updated_at FROM invites WHERE id IN (:a, :b)"),
        {"a": invite.id, "b": other.id},
    )
    stamped = {row.id: (row.used_at, row.used_by, row.updated_at) for row in rows}
    assert stamped[invite.id] == (now, guest.id, now)
    assert stamped[other.id][:2] == (None, None)


class RecordMeetingInvites(SqlInviteRepository):
    def __init__(self, session: AsyncSession, rendezvous: Rendezvous) -> None:
        super().__init__(session)
        self._rendezvous = rendezvous

    async def get_record_for_update(
        self, workspace_id: uuid.UUID, invite_id: uuid.UUID
    ) -> InviteRecordDTO | None:
        record = await super().get_record_for_update(workspace_id, invite_id)
        await self._rendezvous.meet()
        return record


class RecordMeetingUnitOfWork(SqlAlchemyUnitOfWork):
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], rendezvous: Rendezvous
    ) -> None:
        super().__init__(session_factory)
        self._rendezvous = rendezvous

    async def __aenter__(self) -> Self:
        await super().__aenter__()
        self.invites = RecordMeetingInvites(self._session, self._rendezvous)
        return self


class CountMeetingMemberships:
    def __init__(self, inner: MembershipRepository, rendezvous: Rendezvous) -> None:
        self._inner = inner
        self._rendezvous = rendezvous

    async def add(self, workspace_id: uuid.UUID, user_id: uuid.UUID, role: WorkspaceRole) -> bool:
        return await self._inner.add(workspace_id, user_id, role)

    async def get_by_user(self, user_id: uuid.UUID) -> MembershipDTO | None:
        return await self._inner.get_by_user(user_id)

    async def get_role(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> WorkspaceRole | None:
        return await self._inner.get_role(workspace_id, user_id)

    async def list_members(self, workspace_id: uuid.UUID, limit: int) -> list[WorkspaceMemberDTO]:
        return await self._inner.list_members(workspace_id, limit)

    async def count(self, workspace_id: uuid.UUID) -> int:
        members = await self._inner.count(workspace_id)
        await self._rendezvous.meet()
        return members

    async def remove(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
        await self._inner.remove(workspace_id, user_id)

    async def set_role(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, role: WorkspaceRole
    ) -> None:
        await self._inner.set_role(workspace_id, user_id, role)


class CountMeetingUnitOfWork(SqlAlchemyUnitOfWork):
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], rendezvous: Rendezvous
    ) -> None:
        super().__init__(session_factory)
        self._rendezvous = rendezvous

    async def __aenter__(self) -> Self:
        await super().__aenter__()
        self.memberships = CountMeetingMemberships(self.memberships, self._rendezvous)
        return self


async def _accept(
    factory: async_sessionmaker[AsyncSession],
    user: User,
    token: str,
    uow: SqlAlchemyUnitOfWork,
    **quota: int,
) -> MyWorkspaceDTO:
    async with factory() as session:
        user_dto = await SqlUserRepository(session).get(user.id)
    assert user_dto is not None
    return await accept_invite(
        user_dto,
        InviteRedemptionDTO(token=token, client_ip="198.51.100.1"),
        uow,
        FakeLimiter(),
        FakeAudit(),
        FakeEvents(),
        datetime.now(UTC),
        **quota,
    )


async def _scalar(factory: async_sessionmaker[AsyncSession], statement: str, **params: Any) -> Any:
    async with factory() as session:
        return await session.scalar(text(statement), params)


async def test_two_people_meeting_at_one_link_make_one_member(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = new_invite_token()
    async with committing_factory() as session:
        owner, first, second = [await _user(session) for _ in range(3)]
        workspace = await _workspace(session, owner)
        await _invite(session, workspace, owner, token_hash=_hash(token))
        await session.commit()
    rendezvous = Rendezvous(parties=2, patience_seconds=0.5)

    outcomes = await asyncio.gather(
        _accept(
            committing_factory,
            first,
            token,
            RecordMeetingUnitOfWork(committing_factory, rendezvous),
        ),
        _accept(
            committing_factory,
            second,
            token,
            RecordMeetingUnitOfWork(committing_factory, rendezvous),
        ),
        return_exceptions=True,
    )

    assert sorted(type(outcome).__name__ for outcome in outcomes) == [
        "InviteUsedError",
        "MyWorkspaceDTO",
    ]
    winner = first if isinstance(outcomes[0], MyWorkspaceDTO) else second
    members = await _scalar(
        committing_factory,
        "SELECT count(*) FROM memberships WHERE workspace_id = :id",
        id=workspace.id,
    )
    used_by = await _scalar(committing_factory, "SELECT used_by FROM invites")
    assert members == 2
    assert used_by == winner.id


async def test_two_people_meeting_at_the_last_seat_make_one_member(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    tokens = [new_invite_token(), new_invite_token()]
    async with committing_factory() as session:
        owner, first, second = [await _user(session) for _ in range(3)]
        workspace = await _workspace(session, owner)
        for token in tokens:
            await _invite(session, workspace, owner, token_hash=_hash(token))
        await session.commit()
    rendezvous = Rendezvous(parties=2, patience_seconds=0.5)

    outcomes = await asyncio.gather(
        _accept(
            committing_factory,
            first,
            tokens[0],
            CountMeetingUnitOfWork(committing_factory, rendezvous),
            members_quota=2,
        ),
        _accept(
            committing_factory,
            second,
            tokens[1],
            CountMeetingUnitOfWork(committing_factory, rendezvous),
            members_quota=2,
        ),
        return_exceptions=True,
    )

    assert sorted(type(outcome).__name__ for outcome in outcomes) == [
        "MyWorkspaceDTO",
        "QuotaExceededError",
    ]
    members = await _scalar(
        committing_factory,
        "SELECT count(*) FROM memberships WHERE workspace_id = :id",
        id=workspace.id,
    )
    used = await _scalar(
        committing_factory, "SELECT count(*) FROM invites WHERE used_at IS NOT NULL"
    )
    assert members == 2
    assert used == 1


async def test_accept_waits_for_a_deletion_of_the_workspace_and_finds_nothing(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = new_invite_token()
    async with committing_factory() as session:
        owner, guest = await _user(session), await _user(session)
        workspace = await _workspace(session, owner)
        await _invite(session, workspace, owner, token_hash=_hash(token))
        await session.commit()

    async with committing_factory() as deleting:
        await deleting.execute(text("DELETE FROM workspaces WHERE id = :id"), {"id": workspace.id})
        accepting = asyncio.create_task(
            _accept(committing_factory, guest, token, SqlAlchemyUnitOfWork(committing_factory))
        )
        await asyncio.sleep(0.3)
        waited = not accepting.done()
        await deleting.commit()
    [outcome] = await asyncio.gather(accepting, return_exceptions=True)

    assert waited is True
    assert isinstance(outcome, InviteNotFoundError)
    assert (
        await _scalar(
            committing_factory,
            "SELECT count(*) FROM memberships WHERE user_id = :id",
            id=guest.id,
        )
        == 0
    )


async def test_accept_waiting_behind_a_revocation_does_not_deadlock(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = new_invite_token()
    async with committing_factory() as session:
        owner, guest = await _user(session), await _user(session)
        workspace = await _workspace(session, owner)
        invite = await _invite(session, workspace, owner, token_hash=_hash(token))
        await session.commit()

    async with committing_factory() as revoking:
        await SqlWorkspaceRepository(revoking).lock(workspace.id)
        accepting = asyncio.create_task(
            _accept(committing_factory, guest, token, SqlAlchemyUnitOfWork(committing_factory))
        )
        await asyncio.sleep(0.3)
        record = await SqlInviteRepository(revoking).get_record_for_update(workspace.id, invite.id)
        await SqlInviteRepository(revoking).mark_revoked(invite.id)
        await revoking.commit()
    [outcome] = await asyncio.gather(accepting, return_exceptions=True)

    assert record is not None
    assert isinstance(outcome, InviteRevokedError)


async def _remaining(session: AsyncSession) -> set[uuid.UUID]:
    rows = await session.execute(select(Invite.id))
    return set(rows.scalars())


async def test_purge_removes_invites_finished_more_than_the_given_time_ago(
    session: AsyncSession,
) -> None:
    author = await _user(session)
    guest = await _user(session)
    first = await _workspace(session, author)
    second = await _workspace(session, await _user(session))
    now = await _now(session)
    month_ago = now - timedelta(days=31)
    yesterday = now - timedelta(days=1)
    old = [
        await _invite(session, first, author, used_at=month_ago, used_by=guest.id),
        await _invite(session, first, author, revoked_at=month_ago),
        await _invite(session, first, author, expires_at=month_ago),
        await _invite(session, second, expires_at=month_ago),
    ]
    kept = [
        await _invite(session, first, author),
        await _invite(session, first, author, used_at=yesterday, used_by=guest.id),
        await _invite(session, first, author, revoked_at=yesterday),
        await _invite(session, first, author, expires_at=yesterday),
        await _invite(session, second, created_at=month_ago, expires_at=now + WEEK),
    ]

    await SqlInviteRepository(session).purge(timedelta(days=30))

    remaining = await _remaining(session)
    assert remaining == {invite.id for invite in kept}
    assert not remaining & {invite.id for invite in old}


@pytest.mark.parametrize("column", ["used_at", "revoked_at", "expires_at"])
async def test_purge_keeps_an_invite_finished_exactly_at_the_border(
    session: AsyncSession, column: str
) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    now = await _now(session)
    border = now - timedelta(days=30)
    extra = {"used_by": author.id} if column == "used_at" else {}
    at_border = await _invite(session, workspace, author, **{column: border}, **extra)
    past_border = await _invite(
        session, workspace, author, **{column: border - timedelta(microseconds=1)}, **extra
    )

    await SqlInviteRepository(session).purge(timedelta(days=30))

    remaining = await _remaining(session)
    assert at_border.id in remaining
    assert past_border.id not in remaining


@pytest.mark.parametrize("column", ["used_at", "revoked_at", "expires_at"])
async def test_purge_follows_the_given_retention(session: AsyncSession, column: str) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    now = await _now(session)
    extra = {"used_by": author.id} if column == "used_at" else {}
    invite = await _invite(
        session, workspace, author, **{column: now - timedelta(hours=2)}, **extra
    )

    await SqlInviteRepository(session).purge(timedelta(hours=1))

    assert invite.id not in await _remaining(session)


async def test_purge_leaves_workspaces_and_members_alone(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author, await _user(session))
    now = await _now(session)
    await _invite(session, workspace, author, revoked_at=now - timedelta(days=60))

    await SqlInviteRepository(session).purge(timedelta(days=30))

    assert await session.scalar(select(func.count()).select_from(Workspace)) == 1
    assert await SqlMembershipRepository(session).count(workspace.id) == 2


async def _revoked_at(session: AsyncSession, invite: Invite) -> datetime | None:
    await session.refresh(invite)
    return invite.revoked_at


async def test_revoke_created_by_revokes_active_invites_of_the_author_in_the_workspace(
    session: AsyncSession,
) -> None:
    author = await _user(session)
    workspace = await _workspace(session, await _user(session), author)
    first = await _invite(session, workspace, author)
    second = await _invite(session, workspace, author)
    now = await _now(session)

    revoked = await SqlInviteRepository(session).revoke_created_by(workspace.id, author.id, now)

    assert sorted(revoked) == sorted([first.id, second.id])
    assert [await _revoked_at(session, first), await _revoked_at(session, second)] == [now, now]


async def test_revoke_created_by_keeps_invites_it_must_not_touch(session: AsyncSession) -> None:
    author = await _user(session)
    other = await _user(session)
    workspace = await _workspace(session, other, author)
    neighbour = await _workspace(session, await _user(session))
    now = await _now(session)
    earlier = now - timedelta(hours=1)
    kept = {
        "of another author": await _invite(session, workspace, other),
        "without an author": await _invite(session, workspace),
        "used": await _invite(session, workspace, author, used_at=earlier, used_by=other.id),
        "revoked": await _invite(session, workspace, author, revoked_at=earlier),
        "expired": await _invite(session, workspace, author, expires_at=now),
        "in another workspace": await _invite(session, neighbour, author),
    }
    expected = {name: invite.revoked_at for name, invite in kept.items()}

    revoked = await SqlInviteRepository(session).revoke_created_by(workspace.id, author.id, now)

    assert revoked == []
    assert {name: await _revoked_at(session, invite) for name, invite in kept.items()} == expected


async def test_revoke_created_by_judges_expiry_by_the_given_moment(session: AsyncSession) -> None:
    author = await _user(session)
    workspace = await _workspace(session, author)
    now = await _now(session)
    await _invite(session, workspace, author, expires_at=now + timedelta(hours=1))
    lasting = await _invite(session, workspace, author, expires_at=now + timedelta(hours=3))

    revoked = await SqlInviteRepository(session).revoke_created_by(
        workspace.id, author.id, now + timedelta(hours=2)
    )

    assert revoked == [lasting.id]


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


async def test_invite_created_while_its_author_leaves_is_revoked_with_the_departure(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with committing_factory() as session:
        owner = await _user(session)
        leaver = await _user(session)
        workspace = await _workspace(session, owner, leaver)
        await session.commit()
        now = await _now(session)
    access = WorkspaceAccessDTO(
        workspace_id=workspace.id, user_id=leaver.id, role=WorkspaceRole.MEMBER
    )
    gate = Gate(patience_seconds=0.5)
    creating = asyncio.create_task(
        create_invite(
            access,
            MeetingUnitOfWork(committing_factory, gate),
            FakeLimiter(),
            FakeEvents(),
            FakeAudit(),
            "https://recipes.example.org",
            now,
        )
    )
    async with asyncio.timeout(5):
        await gate.reached.wait()

    await leave_workspace(access, SqlAlchemyUnitOfWork(committing_factory), FakeAudit(), now)
    gate.opened.set()
    created = await creating

    async with committing_factory() as session:
        invite = await session.get(Invite, created.invite.id)
        assert invite is not None
        assert invite.revoked_at is not None
        assert await session.get(Membership, leaver.id) is None


async def _someone_waits_for_a_lock(factory: async_sessionmaker[AsyncSession]) -> None:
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


async def test_owner_opening_their_link_while_creating_an_invite_does_not_deadlock(
    committing_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = new_invite_token()
    async with committing_factory() as session:
        owner = await _user(session)
        workspace = await _workspace(session, owner)
        await _invite(session, workspace, owner, token_hash=_hash(token))
        await session.commit()
        now = await _now(session)
    access = WorkspaceAccessDTO(
        workspace_id=workspace.id, user_id=owner.id, role=WorkspaceRole.OWNER
    )
    gate = Gate(patience_seconds=5)
    creating = asyncio.create_task(
        create_invite(
            access,
            MeetingUnitOfWork(committing_factory, gate),
            FakeLimiter(),
            FakeEvents(),
            FakeAudit(),
            "https://recipes.example.org",
            now,
        )
    )
    async with asyncio.timeout(5):
        await gate.reached.wait()
    accepting = asyncio.create_task(
        _accept(committing_factory, owner, token, SqlAlchemyUnitOfWork(committing_factory))
    )
    try:
        await _someone_waits_for_a_lock(committing_factory)
    finally:
        gate.opened.set()
    created, accepted = await asyncio.gather(creating, accepting)

    assert accepted.role == WorkspaceRole.OWNER
    author = await _scalar(
        committing_factory, "SELECT created_by FROM invites WHERE id = :id", id=created.invite.id
    )
    assert author == owner.id
