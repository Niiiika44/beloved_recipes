import uuid
from datetime import timedelta

import pytest
from fakes import (
    INVITE_CREATED_AT,
    INVITE_REVOKED_AT,
    INVITE_USED_AT,
    WORKSPACE_CREATED_AT,
    FakeAudit,
    FakeEvents,
    FakeInvites,
    FakeLimiter,
    FakeUnitOfWork,
    StoredInvite,
    make_user,
)

from app.core.exceptions import DependencyUnavailableError, QuotaExceededError, RateLimitedError
from app.modules.identity.domain.enums import WorkspaceRole, WorkspaceTheme
from app.modules.identity.domain.exceptions import (
    AlreadyInWorkspaceError,
    InvalidSessionError,
    InviteExpiredError,
    InviteNotFoundError,
    InviteRevokedError,
    InviteUsedError,
)
from app.modules.identity.domain.invites import invite_token_hash, new_invite_token
from app.modules.identity.domain.limits import INVITE_REDEEM_IP_LIMIT
from app.modules.identity.service.dto import (
    InviteAuthorDTO,
    InviteDTO,
    InvitePreviewDTO,
    InviteRecordDTO,
    InviteRedemptionDTO,
    MembershipDTO,
    MyWorkspaceDTO,
    UserDTO,
    WorkspaceDTO,
)
from app.modules.identity.service.invites import accept_invite, preview_invite

NOW = INVITE_CREATED_AT + timedelta(hours=1)
CLIENT_IP = "203.0.113.7"


class VanishingInvites(FakeInvites):
    async def get_record_for_update(
        self, workspace_id: uuid.UUID, invite_id: uuid.UUID
    ) -> InviteRecordDTO | None:
        await super().get_record_for_update(workspace_id, invite_id)
        return None


class Invitation:
    def __init__(self, retry_after: int | None = None, failure: Exception | None = None) -> None:
        self.owner = make_user("Anna", nickname="anna")
        self.guest = make_user("Boris", nickname="boris")
        self.uow = FakeUnitOfWork([self.owner, self.guest])
        self.limiter = FakeLimiter(self.uow, retry_after=retry_after, failure=failure)
        self.events = FakeEvents()
        self.audit = FakeAudit(self.uow)
        self.workspace = self.add_workspace("Дом", self.owner)
        self.token = new_invite_token()
        self.stored = self.add_invite(self.workspace, self.token)

    def add_workspace(self, name: str, owner: UserDTO) -> WorkspaceDTO:
        workspace = WorkspaceDTO(
            id=uuid.uuid7(), name=name, theme=WorkspaceTheme.LIGHT, created_at=WORKSPACE_CREATED_AT
        )
        self.uow.workspace_records[workspace.id] = workspace
        self.join(owner, workspace, WorkspaceRole.OWNER)
        return workspace

    def join(
        self, user: UserDTO, workspace: WorkspaceDTO, role: WorkspaceRole = WorkspaceRole.MEMBER
    ) -> None:
        self.uow.membership_records[user.id] = MembershipDTO(
            workspace_id=workspace.id, workspace_name=workspace.name, role=role
        )

    def add_invite(self, workspace: WorkspaceDTO, token: str) -> StoredInvite:
        invite = InviteDTO(
            id=uuid.uuid7(),
            created_by=InviteAuthorDTO(nickname="anna", display_name="Anna"),
            created_at=INVITE_CREATED_AT,
            expires_at=INVITE_CREATED_AT + timedelta(days=7),
        )
        stored = StoredInvite(
            workspace_id=workspace.id, invite=invite, token_hash=invite_token_hash(token)
        )
        self.uow.invite_records[invite.id] = stored
        return stored

    def expire(self) -> None:
        self.stored.invite = InviteDTO(
            id=self.stored.invite.id,
            created_by=self.stored.invite.created_by,
            created_at=INVITE_CREATED_AT,
            expires_at=NOW,
        )

    def spoil(self, status: str) -> None:
        if status == "used":
            self.stored.used_at = INVITE_USED_AT
            self.stored.used_by = self.owner.id
        elif status == "revoked":
            self.stored.revoked_at = INVITE_REVOKED_AT
        else:
            self.expire()

    def redemption(
        self, token: str | None = None, client_ip: str | None = CLIENT_IP
    ) -> InviteRedemptionDTO:
        return InviteRedemptionDTO(
            token=self.token if token is None else token, client_ip=client_ip
        )

    async def preview(
        self, token: str | None = None, client_ip: str | None = CLIENT_IP
    ) -> InvitePreviewDTO:
        return await preview_invite(
            self.redemption(token, client_ip), self.uow, self.limiter, self.events, NOW
        )

    async def accept(
        self, user: UserDTO | None = None, token: str | None = None, **quota: int
    ) -> MyWorkspaceDTO:
        return await accept_invite(
            user or self.guest,
            self.redemption(token),
            self.uow,
            self.limiter,
            self.audit,
            self.events,
            NOW,
            **quota,
        )


SPOILED = [
    ("used", InviteUsedError),
    ("revoked", InviteRevokedError),
    ("expired", InviteExpiredError),
]


async def test_preview_shows_where_the_invite_leads() -> None:
    invitation = Invitation()

    preview = await invitation.preview()

    assert preview == InvitePreviewDTO(
        workspace_name="Дом",
        member_count=1,
        inviter=InviteAuthorDTO(nickname="anna", display_name="Anna"),
        expires_at=INVITE_CREATED_AT + timedelta(days=7),
    )
    assert invitation.uow.calls == ["hit", "find_invite", "get_preview"]
    assert invitation.uow.commits == 0
    assert invitation.events.recorded == []


async def test_preview_counts_attempts_per_address_before_the_transaction() -> None:
    invitation = Invitation()

    await invitation.preview()

    assert invitation.limiter.hits == [(f"invite_redeem_ip:{CLIENT_IP}", INVITE_REDEEM_IP_LIMIT)]
    assert invitation.limiter.hit_inside_uow == [False]


async def test_preview_without_an_address_shares_the_unknown_counter() -> None:
    invitation = Invitation()

    await invitation.preview(client_ip=None)

    assert invitation.limiter.hits == [("invite_redeem_ip:unknown", INVITE_REDEEM_IP_LIMIT)]


async def test_rate_limited_preview_reads_nothing() -> None:
    invitation = Invitation(retry_after=40)

    with pytest.raises(RateLimitedError) as excinfo:
        await invitation.preview()

    assert excinfo.value.retry_after_seconds == 40
    assert invitation.events.recorded == [("rate_limited", "invite_redeem", "ip")]
    assert invitation.uow.calls == ["hit"]


async def test_limiter_failure_stops_the_preview() -> None:
    invitation = Invitation(failure=DependencyUnavailableError("limiter is down"))

    with pytest.raises(DependencyUnavailableError):
        await invitation.preview()

    assert invitation.uow.calls == ["hit"]


@pytest.mark.parametrize(
    "token", ["short", "a" * 44, "a" * 42 + "="], ids=["short", "long", "padded"]
)
async def test_malformed_token_is_rejected_without_the_database(token: str) -> None:
    invitation = Invitation()

    with pytest.raises(InviteNotFoundError):
        await invitation.preview(token=token)

    assert invitation.uow.calls == ["hit"]
    assert invitation.events.recorded == [("invite_rejected", "-", "malformed")]


async def test_unknown_token_is_not_found() -> None:
    invitation = Invitation()

    with pytest.raises(InviteNotFoundError):
        await invitation.preview(token=new_invite_token())

    assert invitation.uow.calls == ["hit", "find_invite"]
    assert invitation.events.recorded == [("invite_rejected", "-", "unknown")]


@pytest.mark.parametrize(("status", "error"), SPOILED)
async def test_spoiled_invite_has_no_preview(status: str, error: type[Exception]) -> None:
    invitation = Invitation()
    invitation.spoil(status)

    with pytest.raises(error):
        await invitation.preview()

    assert invitation.uow.calls == ["hit", "find_invite"]
    assert invitation.events.recorded == [("invite_rejected", "-", status)]


async def test_redemption_hides_its_token_from_repr() -> None:
    invitation = Invitation()

    assert invitation.token not in repr(invitation.redemption())


async def test_guest_joins_as_a_member_and_the_invite_is_used() -> None:
    invitation = Invitation()

    joined = await invitation.accept()

    assert joined == MyWorkspaceDTO(workspace=invitation.workspace, role=WorkspaceRole.MEMBER)
    assert invitation.uow.membership_records[invitation.guest.id] == MembershipDTO(
        workspace_id=invitation.workspace.id, workspace_name="Дом", role=WorkspaceRole.MEMBER
    )
    assert invitation.stored.used_at == INVITE_USED_AT
    assert invitation.stored.used_by == invitation.guest.id
    assert invitation.uow.commits == 1
    assert invitation.events.recorded == []


async def test_joining_locks_user_then_workspace_then_invite_and_audits_after_commit() -> None:
    invitation = Invitation()

    await invitation.accept()

    assert invitation.uow.calls == [
        "hit",
        "get_for_update",
        "find_invite",
        "lock_workspace",
        "lock_invite",
        "get_by_user",
        "count_members",
        "add_membership",
        "use_invite",
        "get_workspace",
        "commit",
        "member_joined",
    ]
    assert invitation.audit.recorded == [
        (
            "member_joined",
            str(invitation.workspace.id),
            str(invitation.guest.id),
            str(invitation.stored.invite.id),
        )
    ]


async def test_accept_shares_the_address_counter_with_the_preview() -> None:
    invitation = Invitation()

    await invitation.preview()
    await invitation.accept()

    [preview_hit, accept_hit] = invitation.limiter.hits
    assert preview_hit == accept_hit == (f"invite_redeem_ip:{CLIENT_IP}", INVITE_REDEEM_IP_LIMIT)
    assert invitation.limiter.hit_inside_uow == [False, False]


async def test_rate_limited_accept_touches_nothing() -> None:
    invitation = Invitation(retry_after=40)

    with pytest.raises(RateLimitedError):
        await invitation.accept()

    assert invitation.events.recorded == [("rate_limited", "invite_redeem", "ip")]
    assert invitation.uow.calls == ["hit"]
    assert invitation.guest.id not in invitation.uow.membership_records


async def test_malformed_token_is_rejected_before_any_lock() -> None:
    invitation = Invitation()

    with pytest.raises(InviteNotFoundError):
        await invitation.accept(token="short")

    assert invitation.uow.calls == ["hit"]
    assert invitation.events.recorded == [
        ("invite_rejected", str(invitation.guest.id), "malformed")
    ]


async def test_deleted_user_cannot_accept() -> None:
    invitation = Invitation()
    ghost = make_user("Ghost", nickname="ghost")

    with pytest.raises(InvalidSessionError):
        await invitation.accept(user=ghost)

    assert invitation.uow.calls == ["hit", "get_for_update"]
    assert invitation.stored.used_at is None


async def test_unknown_token_is_not_found_for_a_signed_in_user() -> None:
    invitation = Invitation()

    with pytest.raises(InviteNotFoundError):
        await invitation.accept(token=new_invite_token())

    assert invitation.uow.calls == ["hit", "get_for_update", "find_invite"]
    assert invitation.events.recorded == [("invite_rejected", str(invitation.guest.id), "unknown")]


async def test_invite_of_a_workspace_deleted_meanwhile_is_not_found() -> None:
    invitation = Invitation()
    del invitation.uow.workspace_records[invitation.workspace.id]

    with pytest.raises(InviteNotFoundError):
        await invitation.accept()

    assert invitation.uow.calls == ["hit", "get_for_update", "find_invite", "lock_workspace"]
    assert invitation.events.recorded == [("invite_rejected", str(invitation.guest.id), "unknown")]


async def test_invite_gone_before_its_lock_is_not_found() -> None:
    invitation = Invitation()
    invitation.uow.invites = VanishingInvites(invitation.uow)

    with pytest.raises(InviteNotFoundError):
        await invitation.accept()

    assert invitation.uow.calls[-1] == "lock_invite"
    assert invitation.events.recorded == [("invite_rejected", str(invitation.guest.id), "unknown")]
    assert invitation.guest.id not in invitation.uow.membership_records


@pytest.mark.parametrize("status", ["active", "used", "revoked", "expired"])
async def test_member_of_the_same_workspace_gets_it_back_untouched(status: str) -> None:
    invitation = Invitation()
    invitation.join(invitation.guest, invitation.workspace)
    if status != "active":
        invitation.spoil(status)
    before = (invitation.stored.used_at, invitation.stored.revoked_at)

    joined = await invitation.accept()

    assert joined == MyWorkspaceDTO(workspace=invitation.workspace, role=WorkspaceRole.MEMBER)
    assert (invitation.stored.used_at, invitation.stored.revoked_at) == before
    assert invitation.uow.calls[-2:] == ["get_by_user", "get_workspace"]
    assert invitation.uow.commits == 0
    assert invitation.audit.recorded == []
    assert invitation.events.recorded == []


async def test_owner_following_their_own_link_stays_owner() -> None:
    invitation = Invitation()

    joined = await invitation.accept(user=invitation.owner)

    assert joined.role == WorkspaceRole.OWNER
    assert invitation.stored.used_at is None


@pytest.mark.parametrize("status", ["active", "used"])
async def test_member_of_another_workspace_must_leave_first(status: str) -> None:
    invitation = Invitation()
    elsewhere = invitation.add_workspace("Чужой", make_user("Dima", nickname="dima"))
    invitation.join(invitation.guest, elsewhere)
    if status == "used":
        invitation.spoil("used")

    with pytest.raises(AlreadyInWorkspaceError):
        await invitation.accept()

    assert invitation.uow.membership_records[invitation.guest.id].workspace_id == elsewhere.id
    assert "use_invite" not in invitation.uow.calls
    assert invitation.events.recorded == []


@pytest.mark.parametrize(("status", "error"), SPOILED)
async def test_spoiled_invite_cannot_be_accepted(status: str, error: type[Exception]) -> None:
    invitation = Invitation()
    invitation.spoil(status)

    with pytest.raises(error):
        await invitation.accept()

    assert invitation.guest.id not in invitation.uow.membership_records
    assert invitation.uow.calls[-1] == "get_by_user"
    assert invitation.events.recorded == [("invite_rejected", str(invitation.guest.id), status)]
    assert invitation.audit.recorded == []


async def test_full_workspace_keeps_the_invite_unused() -> None:
    invitation = Invitation()

    with pytest.raises(QuotaExceededError) as excinfo:
        await invitation.accept(members_quota=1)

    assert (excinfo.value.quota, excinfo.value.limit) == ("members", 1)
    assert invitation.stored.used_at is None
    assert invitation.guest.id not in invitation.uow.membership_records
    assert invitation.uow.commits == 0


async def test_default_seat_quota_is_ten() -> None:
    invitation = Invitation()
    for index in range(9):
        invitation.join(make_user(f"Guest{index}"), invitation.workspace)

    with pytest.raises(QuotaExceededError) as excinfo:
        await invitation.accept()

    assert excinfo.value.limit == 10


async def test_last_free_seat_can_be_taken() -> None:
    invitation = Invitation()

    joined = await invitation.accept(members_quota=2)

    assert joined.role == WorkspaceRole.MEMBER


async def test_membership_inserted_by_someone_else_keeps_the_invite_unused() -> None:
    invitation = Invitation()
    invitation.uow.membership_conflict = True

    with pytest.raises(AlreadyInWorkspaceError):
        await invitation.accept()

    assert invitation.stored.used_at is None
    assert invitation.uow.commits == 0
    assert invitation.audit.recorded == []
