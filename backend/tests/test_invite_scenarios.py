import hashlib
import re
import uuid
from datetime import timedelta

import pytest
from fakes import (
    INVITE_CREATED_AT,
    INVITE_REVOKED_AT,
    WORKSPACE_CREATED_AT,
    FakeAudit,
    FakeEvents,
    FakeLimiter,
    FakeUnitOfWork,
    StoredInvite,
    make_user,
)

from app.core.exceptions import (
    DependencyUnavailableError,
    QuotaExceededError,
    RateLimitedError,
    WorkspaceNotFoundError,
)
from app.modules.identity.domain.enums import WorkspaceRole, WorkspaceTheme
from app.modules.identity.domain.exceptions import (
    InviteNotFoundError,
    InviteUsedError,
)
from app.modules.identity.domain.limits import INVITE_CREATE_LIMIT
from app.modules.identity.service.dto import (
    CreatedInviteDTO,
    InviteAuthorDTO,
    InviteDTO,
    MembershipDTO,
    UserDTO,
    WorkspaceAccessDTO,
    WorkspaceDTO,
)
from app.modules.identity.service.invites import create_invite, list_invites, revoke_invite

BASE_URL = "https://recipes.example.org"
NOW = INVITE_CREATED_AT + timedelta(hours=1)
LINK = re.compile(r"https://recipes\.example\.org/invite#token=([A-Za-z0-9_-]{43})")


class Workspace:
    def __init__(
        self,
        retry_after: int | None = None,
        failure: Exception | None = None,
        role: WorkspaceRole = WorkspaceRole.MEMBER,
    ) -> None:
        self.member = make_user("Boris", nickname="boris")
        self.uow = FakeUnitOfWork([self.member])
        self.limiter = FakeLimiter(self.uow, retry_after=retry_after, failure=failure)
        self.events = FakeEvents()
        self.audit = FakeAudit(self.uow)
        self.id = uuid.uuid7()
        self.uow.workspace_records[self.id] = WorkspaceDTO(
            id=self.id, name="Дом", theme=WorkspaceTheme.LIGHT, created_at=WORKSPACE_CREATED_AT
        )
        self.join(self.member, role)
        self.access = WorkspaceAccessDTO(workspace_id=self.id, user_id=self.member.id, role=role)

    def join(self, user: UserDTO, role: WorkspaceRole = WorkspaceRole.MEMBER) -> None:
        self.uow.membership_records[user.id] = MembershipDTO(
            workspace_id=self.id, workspace_name="Дом", role=role
        )

    def add_members(self, count: int) -> None:
        for index in range(count):
            self.join(make_user(f"Guest{index}"))

    def store(
        self, workspace_id: uuid.UUID | None = None, expires_in: timedelta = timedelta(days=7)
    ) -> StoredInvite:
        invite = InviteDTO(
            id=uuid.uuid7(),
            created_by=None,
            created_at=INVITE_CREATED_AT,
            expires_at=NOW + expires_in,
        )
        stored = StoredInvite(workspace_id=workspace_id or self.id, invite=invite)
        self.uow.invite_records[invite.id] = stored
        return stored

    def leave(self) -> None:
        del self.uow.membership_records[self.member.id]

    async def create(self, **quotas: int) -> CreatedInviteDTO:
        return await create_invite(
            self.access,
            self.uow,
            self.limiter,
            self.events,
            self.audit,
            BASE_URL,
            NOW,
            **quotas,
        )

    async def revoke(self, invite_id: uuid.UUID) -> None:
        await revoke_invite(self.access, invite_id, self.uow, self.audit, NOW)


def _token(created: CreatedInviteDTO) -> str:
    match = LINK.fullmatch(created.url)
    assert match is not None, "link has an unexpected shape"
    return match.group(1)


async def test_member_creates_an_invite_signed_with_their_name() -> None:
    workspace = Workspace()

    created = await workspace.create()

    assert created.invite == InviteDTO(
        id=created.invite.id,
        created_by=InviteAuthorDTO(nickname="boris", display_name="Boris"),
        created_at=INVITE_CREATED_AT,
        expires_at=INVITE_CREATED_AT + timedelta(days=7),
    )
    assert workspace.uow.invite_records[created.invite.id].workspace_id == workspace.id
    assert workspace.uow.commits == 1


async def test_link_carries_the_token_in_the_fragment_of_the_front_page() -> None:
    workspace = Workspace()

    created = await workspace.create()

    assert LINK.fullmatch(created.url)


async def test_only_the_hash_of_the_token_is_stored() -> None:
    workspace = Workspace()

    created = await workspace.create()

    token = _token(created)
    stored = workspace.uow.invite_records[created.invite.id]
    assert stored.token_hash == hashlib.sha256(token.encode()).digest()


async def test_every_invite_gets_its_own_token() -> None:
    workspace = Workspace()

    first = await workspace.create()
    second = await workspace.create()

    assert _token(first) != _token(second)


async def test_created_invite_hides_its_link_from_repr() -> None:
    workspace = Workspace()

    created = await workspace.create()

    assert _token(created) not in repr(created)


async def test_creation_limits_then_locks_checks_and_writes_in_order() -> None:
    workspace = Workspace()

    await workspace.create()

    assert workspace.uow.calls == [
        "hit",
        "lock_workspace",
        "get_role",
        "count_members",
        "count_active_invites",
        "create_invite",
        "commit",
        "invite_created",
    ]


async def test_limit_is_counted_per_workspace_before_the_transaction() -> None:
    workspace = Workspace()

    await workspace.create()

    assert workspace.limiter.hits == [(f"invite_create:{workspace.id}", INVITE_CREATE_LIMIT)]
    assert workspace.limiter.hit_inside_uow == [False]


async def test_creation_is_audited_with_ids_only() -> None:
    workspace = Workspace()

    created = await workspace.create()

    assert workspace.audit.recorded == [
        ("invite_created", str(workspace.id), str(workspace.member.id), str(created.invite.id))
    ]
    assert workspace.events.recorded == []


async def test_rate_limited_creation_touches_nothing() -> None:
    workspace = Workspace(retry_after=600)

    with pytest.raises(RateLimitedError) as excinfo:
        await workspace.create()

    assert excinfo.value.retry_after_seconds == 600
    assert workspace.events.recorded == [("rate_limited", "invite_create", "workspace")]
    assert workspace.uow.calls == ["hit"]
    assert workspace.uow.invite_records == {}
    assert workspace.audit.recorded == []


async def test_limiter_failure_creates_nothing() -> None:
    workspace = Workspace(failure=DependencyUnavailableError("limiter is down"))

    with pytest.raises(DependencyUnavailableError):
        await workspace.create()

    assert workspace.uow.calls == ["hit"]
    assert workspace.uow.invite_records == {}


async def test_member_removed_after_the_access_check_cannot_invite() -> None:
    workspace = Workspace()
    workspace.leave()

    with pytest.raises(WorkspaceNotFoundError):
        await workspace.create()

    assert workspace.uow.calls == ["hit", "lock_workspace", "get_role"]
    assert workspace.uow.invite_records == {}
    assert workspace.audit.recorded == []


async def test_deleted_workspace_cannot_get_invites() -> None:
    workspace = Workspace()
    del workspace.uow.workspace_records[workspace.id]

    with pytest.raises(WorkspaceNotFoundError):
        await workspace.create()

    assert workspace.uow.calls == ["hit", "lock_workspace"]


@pytest.mark.parametrize("role", list(WorkspaceRole))
async def test_any_member_may_invite(role: WorkspaceRole) -> None:
    workspace = Workspace(role=role)

    created = await workspace.create()

    assert created.invite.id in workspace.uow.invite_records


async def test_full_workspace_refuses_new_invites() -> None:
    workspace = Workspace()
    workspace.add_members(1)

    with pytest.raises(QuotaExceededError) as excinfo:
        await workspace.create(members_quota=2)

    assert (excinfo.value.quota, excinfo.value.limit) == ("members", 2)
    assert workspace.uow.invite_records == {}
    assert workspace.uow.commits == 0
    assert workspace.audit.recorded == []


async def test_workspace_with_a_free_seat_may_invite() -> None:
    workspace = Workspace()

    created = await workspace.create(members_quota=2)

    assert created.invite.id in workspace.uow.invite_records


async def test_members_of_other_workspaces_do_not_take_seats() -> None:
    workspace = Workspace()
    neighbour = Workspace()
    workspace.uow.membership_records.update(
        {
            uuid.uuid7(): MembershipDTO(
                workspace_id=neighbour.id, workspace_name="Сосед", role=WorkspaceRole.MEMBER
            )
            for _ in range(3)
        }
    )

    created = await workspace.create(members_quota=2)

    assert created.invite.id in workspace.uow.invite_records


async def test_default_members_quota_is_ten() -> None:
    workspace = Workspace()
    workspace.add_members(9)

    with pytest.raises(QuotaExceededError) as excinfo:
        await workspace.create()

    assert (excinfo.value.quota, excinfo.value.limit) == ("members", 10)


async def test_active_invites_are_capped_by_the_quota() -> None:
    workspace = Workspace()
    workspace.store()
    workspace.store()

    with pytest.raises(QuotaExceededError) as excinfo:
        await workspace.create(active_quota=2)

    assert (excinfo.value.quota, excinfo.value.limit) == ("invites", 2)
    assert len(workspace.uow.invite_records) == 2
    assert workspace.audit.recorded == []


async def test_default_active_invites_quota_is_ten() -> None:
    workspace = Workspace()
    for _ in range(10):
        workspace.store()

    with pytest.raises(QuotaExceededError) as excinfo:
        await workspace.create()

    assert (excinfo.value.quota, excinfo.value.limit) == ("invites", 10)


async def test_members_quota_is_checked_before_the_invites_quota() -> None:
    workspace = Workspace()
    workspace.add_members(1)
    workspace.store()

    with pytest.raises(QuotaExceededError) as excinfo:
        await workspace.create(members_quota=2, active_quota=1)

    assert excinfo.value.quota == "members"


async def test_finished_invites_free_the_quota() -> None:
    workspace = Workspace()
    workspace.store().used_at = INVITE_CREATED_AT
    workspace.store().revoked_at = INVITE_REVOKED_AT
    workspace.store(expires_in=timedelta(0))
    workspace.store(workspace_id=uuid.uuid7())

    created = await workspace.create(active_quota=1)

    assert created.invite.id in workspace.uow.invite_records


async def test_active_invites_are_listed_with_the_quota_plus_one_bound() -> None:
    workspace = Workspace()
    older = workspace.store()
    newer = workspace.store()
    workspace.store().revoked_at = INVITE_REVOKED_AT
    workspace.store(workspace_id=uuid.uuid7())

    found = await list_invites(workspace.access, workspace.uow, NOW)

    assert found == [newer.invite, older.invite]
    assert workspace.uow.invite_limits == [11]
    assert workspace.uow.calls == ["list_active_invites"]


async def test_list_bound_follows_the_given_quota() -> None:
    workspace = Workspace()
    for _ in range(4):
        workspace.store()

    found = await list_invites(workspace.access, workspace.uow, NOW, active_quota=2)

    assert workspace.uow.invite_limits == [3]
    assert len(found) == 3


async def test_list_uses_the_given_moment_to_drop_expired_invites() -> None:
    workspace = Workspace()
    workspace.store(expires_in=timedelta(0))

    assert await list_invites(workspace.access, workspace.uow, NOW) == []


async def test_active_invite_is_revoked_and_audited_after_commit() -> None:
    workspace = Workspace()
    stored = workspace.store()

    await workspace.revoke(stored.invite.id)

    assert stored.revoked_at == INVITE_REVOKED_AT
    assert workspace.uow.calls == [
        "lock_workspace",
        "get_role",
        "lock_invite",
        "revoke_invite",
        "commit",
        "invite_revoked",
    ]
    assert workspace.audit.recorded == [
        ("invite_revoked", str(workspace.id), str(workspace.member.id), str(stored.invite.id))
    ]


async def test_expired_invite_can_be_revoked() -> None:
    workspace = Workspace()
    stored = workspace.store(expires_in=-timedelta(days=1))

    await workspace.revoke(stored.invite.id)

    assert stored.revoked_at == INVITE_REVOKED_AT
    assert workspace.uow.commits == 1


async def test_revoking_twice_changes_nothing_the_second_time() -> None:
    workspace = Workspace()
    stored = workspace.store()
    stored.revoked_at = NOW - timedelta(minutes=5)

    await workspace.revoke(stored.invite.id)

    assert stored.revoked_at == NOW - timedelta(minutes=5)
    assert "revoke_invite" not in workspace.uow.calls
    assert workspace.uow.commits == 0
    assert workspace.audit.recorded == []


async def test_used_invite_cannot_be_revoked() -> None:
    workspace = Workspace()
    stored = workspace.store()
    stored.used_at = INVITE_CREATED_AT

    with pytest.raises(InviteUsedError):
        await workspace.revoke(stored.invite.id)

    assert stored.revoked_at is None
    assert workspace.uow.commits == 0
    assert workspace.audit.recorded == []


async def test_unknown_invite_is_not_found() -> None:
    workspace = Workspace()

    with pytest.raises(InviteNotFoundError):
        await workspace.revoke(uuid.uuid7())

    assert workspace.uow.commits == 0


async def test_invite_of_another_workspace_is_not_found() -> None:
    workspace = Workspace()
    foreign = workspace.store(workspace_id=uuid.uuid7())

    with pytest.raises(InviteNotFoundError):
        await workspace.revoke(foreign.invite.id)

    assert foreign.revoked_at is None


async def test_member_removed_after_the_access_check_cannot_revoke() -> None:
    workspace = Workspace()
    stored = workspace.store()
    workspace.leave()

    with pytest.raises(WorkspaceNotFoundError):
        await workspace.revoke(stored.invite.id)

    assert workspace.uow.calls == ["lock_workspace", "get_role"]
    assert stored.revoked_at is None


async def test_invite_of_a_deleted_workspace_cannot_be_revoked() -> None:
    workspace = Workspace()
    stored = workspace.store()
    del workspace.uow.workspace_records[workspace.id]

    with pytest.raises(WorkspaceNotFoundError):
        await workspace.revoke(stored.invite.id)

    assert workspace.uow.calls == ["lock_workspace"]
