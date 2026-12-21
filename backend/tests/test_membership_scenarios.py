import uuid
from datetime import timedelta

import pytest
from fakes import (
    INVITE_CREATED_AT,
    INVITE_REVOKED_AT,
    WORKSPACE_CREATED_AT,
    FakeAudit,
    FakeUnitOfWork,
    StoredInvite,
    make_user,
)

from app.core.exceptions import WorkspaceNotFoundError
from app.modules.identity.domain.enums import WorkspaceRole, WorkspaceTheme
from app.modules.identity.domain.exceptions import (
    MemberNotFoundError,
    OwnerCannotLeaveError,
    WorkspaceOwnerOnlyError,
)
from app.modules.identity.service.dto import (
    InviteDTO,
    MembershipDTO,
    MyWorkspaceDTO,
    UserDTO,
    WorkspaceAccessDTO,
    WorkspaceDTO,
)
from app.modules.identity.service.memberships import (
    leave_workspace,
    remove_member,
    transfer_ownership,
)

NOW = INVITE_CREATED_AT + timedelta(hours=1)
OWNER = WorkspaceRole.OWNER
MEMBER = WorkspaceRole.MEMBER


class Household:
    def __init__(self, *people: UserDTO) -> None:
        self.uow = FakeUnitOfWork(people)
        self.audit = FakeAudit(self.uow)
        self.id = self.add_workspace()

    def add_workspace(self) -> uuid.UUID:
        workspace_id = uuid.uuid7()
        self.uow.workspace_records[workspace_id] = WorkspaceDTO(
            id=workspace_id, name="Дом", theme=WorkspaceTheme.LIGHT, created_at=WORKSPACE_CREATED_AT
        )
        return workspace_id

    def join(
        self, user: UserDTO, role: WorkspaceRole, workspace_id: uuid.UUID | None = None
    ) -> None:
        self.uow.membership_records[user.id] = MembershipDTO(
            workspace_id=workspace_id or self.id, workspace_name="Дом", role=role
        )

    def invite(
        self,
        author: UserDTO,
        workspace_id: uuid.UUID | None = None,
        expires_in: timedelta = timedelta(days=7),
    ) -> StoredInvite:
        invite = InviteDTO(
            id=uuid.uuid7(),
            created_by=None,
            created_at=INVITE_CREATED_AT,
            expires_at=NOW + expires_in,
        )
        stored = StoredInvite(
            workspace_id=workspace_id or self.id, invite=invite, author_id=author.id
        )
        self.uow.invite_records[invite.id] = stored
        return stored

    def role_of(self, user: UserDTO) -> WorkspaceRole | None:
        membership = self.uow.membership_records.get(user.id)
        return None if membership is None else membership.role


class Departure(Household):
    def __init__(
        self, role: WorkspaceRole = WorkspaceRole.MEMBER, seen_as: WorkspaceRole | None = None
    ) -> None:
        self.leaver = make_user("Boris", nickname="boris")
        self.other = make_user("Anna", nickname="anna")
        super().__init__(self.leaver, self.other)
        other_role = WorkspaceRole.OWNER if role == WorkspaceRole.MEMBER else WorkspaceRole.MEMBER
        self.join(self.leaver, role)
        self.join(self.other, other_role)
        self.access = WorkspaceAccessDTO(
            workspace_id=self.id,
            user_id=self.leaver.id,
            role=role if seen_as is None else seen_as,
        )

    async def leave(self) -> None:
        await leave_workspace(self.access, self.uow, self.audit, NOW)


class Kitchen(Household):
    def __init__(self) -> None:
        self.owner = make_user("Anna", nickname="anna")
        self.member = make_user("Boris", nickname="boris")
        self.guest = make_user("Chen", nickname="chen")
        self.stranger = make_user("Vera", nickname="vera")
        super().__init__(self.owner, self.member, self.guest, self.stranger)
        self.join(self.owner, OWNER)
        self.join(self.member, MEMBER)
        self.join(self.guest, MEMBER)

    def workspace(self) -> WorkspaceDTO:
        return self.uow.workspace_records[self.id]

    def roles(self) -> tuple[WorkspaceRole | None, ...]:
        return tuple(self.role_of(user) for user in (self.owner, self.member, self.guest))

    def hand_over_behind_the_back(self, successor: UserDTO) -> None:
        self.join(self.owner, MEMBER)
        self.join(successor, OWNER)

    def _access(self, user: UserDTO, seen_as: WorkspaceRole | None) -> WorkspaceAccessDTO:
        role = seen_as or self.role_of(user)
        assert role is not None
        return WorkspaceAccessDTO(workspace_id=self.id, user_id=user.id, role=role)

    async def remove(
        self, actor: UserDTO, target: UserDTO, seen_as: WorkspaceRole | None = None
    ) -> None:
        await remove_member(self._access(actor, seen_as), target.id, self.uow, self.audit, NOW)

    async def transfer(
        self, actor: UserDTO, target: UserDTO, seen_as: WorkspaceRole | None = None
    ) -> MyWorkspaceDTO:
        return await transfer_ownership(
            self._access(actor, seen_as), target.id, self.uow, self.audit
        )


async def test_member_leaves_and_the_others_stay() -> None:
    departure = Departure()

    await departure.leave()

    assert departure.role_of(departure.leaver) is None
    assert departure.role_of(departure.other) == WorkspaceRole.OWNER
    assert departure.uow.commits == 1


async def test_active_invites_of_the_leaver_are_revoked() -> None:
    departure = Departure()
    first = departure.invite(departure.leaver)
    second = departure.invite(departure.leaver)

    await departure.leave()

    assert [first.revoked_at, second.revoked_at] == [INVITE_REVOKED_AT, INVITE_REVOKED_AT]


async def test_invites_of_others_and_of_other_workspaces_are_kept() -> None:
    departure = Departure()
    theirs = departure.invite(departure.other)
    elsewhere = departure.invite(departure.leaver, workspace_id=departure.add_workspace())

    await departure.leave()

    assert theirs.revoked_at is None
    assert elsewhere.revoked_at is None


async def test_leaving_uses_the_given_moment_to_find_active_invites() -> None:
    departure = Departure()
    alive = departure.invite(departure.leaver, expires_in=timedelta(minutes=1))
    expired = departure.invite(departure.leaver, expires_in=timedelta(0))

    await departure.leave()

    assert alive.revoked_at == INVITE_REVOKED_AT
    assert expired.revoked_at is None


async def test_leaving_locks_removes_revokes_and_audits_after_commit() -> None:
    departure = Departure()
    departure.invite(departure.leaver)

    await departure.leave()

    assert departure.uow.calls == [
        "lock_workspace",
        "get_role",
        "remove_membership",
        "revoke_created_by",
        "commit",
        "member_left",
        "invite_revoked",
    ]


async def test_departure_and_every_revoked_invite_are_audited_as_the_leavers_acts() -> None:
    departure = Departure()
    first = departure.invite(departure.leaver)
    second = departure.invite(departure.leaver)
    workspace_id, leaver_id = str(departure.id), str(departure.leaver.id)

    await departure.leave()

    assert departure.audit.recorded == [
        ("member_left", workspace_id, leaver_id),
        ("invite_revoked", workspace_id, leaver_id, str(first.invite.id)),
        ("invite_revoked", workspace_id, leaver_id, str(second.invite.id)),
    ]


async def test_leaver_without_invites_is_audited_only_for_leaving() -> None:
    departure = Departure()

    await departure.leave()

    assert departure.audit.recorded == [
        ("member_left", str(departure.id), str(departure.leaver.id))
    ]


async def test_owner_cannot_leave_and_nothing_changes() -> None:
    departure = Departure(role=WorkspaceRole.OWNER)
    mine = departure.invite(departure.leaver)

    with pytest.raises(OwnerCannotLeaveError):
        await departure.leave()

    assert departure.uow.calls == ["lock_workspace", "get_role"]
    assert departure.role_of(departure.leaver) == WorkspaceRole.OWNER
    assert mine.revoked_at is None
    assert departure.audit.recorded == []


async def test_member_who_became_owner_after_the_access_check_cannot_leave() -> None:
    departure = Departure(role=WorkspaceRole.OWNER, seen_as=WorkspaceRole.MEMBER)

    with pytest.raises(OwnerCannotLeaveError):
        await departure.leave()

    assert departure.role_of(departure.leaver) == WorkspaceRole.OWNER


async def test_owner_who_handed_over_after_the_access_check_may_leave() -> None:
    departure = Departure(role=WorkspaceRole.MEMBER, seen_as=WorkspaceRole.OWNER)

    await departure.leave()

    assert departure.role_of(departure.leaver) is None


async def test_member_removed_after_the_access_check_cannot_leave_again() -> None:
    departure = Departure()
    del departure.uow.membership_records[departure.leaver.id]

    with pytest.raises(WorkspaceNotFoundError):
        await departure.leave()

    assert departure.uow.calls == ["lock_workspace", "get_role"]
    assert departure.audit.recorded == []


async def test_deleted_workspace_cannot_be_left() -> None:
    departure = Departure()
    del departure.uow.workspace_records[departure.id]

    with pytest.raises(WorkspaceNotFoundError):
        await departure.leave()

    assert departure.uow.calls == ["lock_workspace"]
    assert departure.role_of(departure.leaver) == WorkspaceRole.MEMBER


async def test_owner_removes_a_member_and_the_others_stay() -> None:
    kitchen = Kitchen()

    await kitchen.remove(kitchen.owner, kitchen.member)

    assert kitchen.roles() == (OWNER, None, MEMBER)
    assert kitchen.uow.commits == 1


async def test_active_invites_of_the_removed_member_are_revoked() -> None:
    kitchen = Kitchen()
    first = kitchen.invite(kitchen.member)
    second = kitchen.invite(kitchen.member)

    await kitchen.remove(kitchen.owner, kitchen.member)

    assert [first.revoked_at, second.revoked_at] == [INVITE_REVOKED_AT, INVITE_REVOKED_AT]


async def test_removal_keeps_invites_of_others_and_of_other_workspaces() -> None:
    kitchen = Kitchen()
    owners = kitchen.invite(kitchen.owner)
    guests = kitchen.invite(kitchen.guest)
    elsewhere = kitchen.invite(kitchen.member, workspace_id=kitchen.add_workspace())

    await kitchen.remove(kitchen.owner, kitchen.member)

    assert [owners.revoked_at, guests.revoked_at, elsewhere.revoked_at] == [None, None, None]


async def test_removal_uses_the_given_moment_to_find_active_invites() -> None:
    kitchen = Kitchen()
    alive = kitchen.invite(kitchen.member, expires_in=timedelta(minutes=1))
    expired = kitchen.invite(kitchen.member, expires_in=timedelta(0))

    await kitchen.remove(kitchen.owner, kitchen.member)

    assert alive.revoked_at == INVITE_REVOKED_AT
    assert expired.revoked_at is None


async def test_removal_locks_checks_both_roles_removes_revokes_and_audits_after_commit() -> None:
    kitchen = Kitchen()
    kitchen.invite(kitchen.member)

    await kitchen.remove(kitchen.owner, kitchen.member)

    assert kitchen.uow.calls == [
        "lock_workspace",
        "get_role",
        "get_role",
        "remove_membership",
        "revoke_created_by",
        "commit",
        "member_removed",
        "invite_revoked",
    ]


async def test_removal_and_every_revoked_invite_are_audited_as_the_owners_acts() -> None:
    kitchen = Kitchen()
    first = kitchen.invite(kitchen.member)
    second = kitchen.invite(kitchen.member)
    workspace_id, owner_id = str(kitchen.id), str(kitchen.owner.id)

    await kitchen.remove(kitchen.owner, kitchen.member)

    assert kitchen.audit.recorded == [
        ("member_removed", workspace_id, owner_id, str(kitchen.member.id)),
        ("invite_revoked", workspace_id, owner_id, str(first.invite.id)),
        ("invite_revoked", workspace_id, owner_id, str(second.invite.id)),
    ]


@pytest.mark.parametrize("target", ["guest", "owner"])
async def test_member_cannot_remove_anyone_and_nothing_changes(target: str) -> None:
    kitchen = Kitchen()
    victim = getattr(kitchen, target)
    theirs = kitchen.invite(victim)

    with pytest.raises(WorkspaceOwnerOnlyError):
        await kitchen.remove(kitchen.member, victim)

    assert kitchen.uow.calls == ["lock_workspace", "get_role"]
    assert kitchen.roles() == (OWNER, MEMBER, MEMBER)
    assert theirs.revoked_at is None
    assert kitchen.audit.recorded == []


async def test_owner_who_handed_over_after_the_access_check_cannot_remove() -> None:
    kitchen = Kitchen()
    kitchen.hand_over_behind_the_back(kitchen.guest)

    with pytest.raises(WorkspaceOwnerOnlyError):
        await kitchen.remove(kitchen.owner, kitchen.member, seen_as=OWNER)

    assert kitchen.roles() == (MEMBER, MEMBER, OWNER)


async def test_member_who_became_owner_after_the_access_check_may_remove() -> None:
    kitchen = Kitchen()
    kitchen.hand_over_behind_the_back(kitchen.guest)

    await kitchen.remove(kitchen.guest, kitchen.member, seen_as=MEMBER)

    assert kitchen.roles() == (MEMBER, None, OWNER)


async def test_removing_someone_outside_any_workspace_is_member_not_found() -> None:
    kitchen = Kitchen()

    with pytest.raises(MemberNotFoundError):
        await kitchen.remove(kitchen.owner, kitchen.stranger)

    assert kitchen.uow.calls == ["lock_workspace", "get_role", "get_role"]
    assert kitchen.audit.recorded == []


async def test_member_of_another_workspace_is_not_found_and_stays_there() -> None:
    kitchen = Kitchen()
    elsewhere = kitchen.add_workspace()
    kitchen.join(kitchen.stranger, OWNER, elsewhere)
    theirs = kitchen.invite(kitchen.stranger, workspace_id=elsewhere)

    with pytest.raises(MemberNotFoundError):
        await kitchen.remove(kitchen.owner, kitchen.stranger)

    assert kitchen.uow.membership_records[kitchen.stranger.id] == MembershipDTO(
        workspace_id=elsewhere, workspace_name="Дом", role=OWNER
    )
    assert theirs.revoked_at is None
    assert kitchen.audit.recorded == []


async def test_member_who_left_after_the_access_check_cannot_remove() -> None:
    kitchen = Kitchen()
    del kitchen.uow.membership_records[kitchen.member.id]

    with pytest.raises(WorkspaceNotFoundError):
        await kitchen.remove(kitchen.member, kitchen.guest, seen_as=MEMBER)

    assert kitchen.uow.calls == ["lock_workspace", "get_role"]
    assert kitchen.roles() == (OWNER, None, MEMBER)


async def test_removal_from_a_deleted_workspace_finds_nothing() -> None:
    kitchen = Kitchen()
    del kitchen.uow.workspace_records[kitchen.id]

    with pytest.raises(WorkspaceNotFoundError):
        await kitchen.remove(kitchen.owner, kitchen.member)

    assert kitchen.uow.calls == ["lock_workspace"]
    assert kitchen.roles() == (OWNER, MEMBER, MEMBER)


async def test_member_removing_themselves_simply_leaves() -> None:
    kitchen = Kitchen()
    mine = kitchen.invite(kitchen.member)
    workspace_id, member_id = str(kitchen.id), str(kitchen.member.id)

    await kitchen.remove(kitchen.member, kitchen.member)

    assert kitchen.roles() == (OWNER, None, MEMBER)
    assert kitchen.uow.calls == [
        "lock_workspace",
        "get_role",
        "remove_membership",
        "revoke_created_by",
        "commit",
        "member_left",
        "invite_revoked",
    ]
    assert kitchen.audit.recorded == [
        ("member_left", workspace_id, member_id),
        ("invite_revoked", workspace_id, member_id, str(mine.invite.id)),
    ]


async def test_owner_removing_themselves_is_refused_like_leaving() -> None:
    kitchen = Kitchen()
    mine = kitchen.invite(kitchen.owner)

    with pytest.raises(OwnerCannotLeaveError):
        await kitchen.remove(kitchen.owner, kitchen.owner)

    assert kitchen.roles() == (OWNER, MEMBER, MEMBER)
    assert mine.revoked_at is None
    assert kitchen.audit.recorded == []


async def test_owner_hands_over_and_becomes_a_member() -> None:
    kitchen = Kitchen()

    result = await kitchen.transfer(kitchen.owner, kitchen.member)

    assert result == MyWorkspaceDTO(workspace=kitchen.workspace(), role=MEMBER)
    assert kitchen.roles() == (MEMBER, OWNER, MEMBER)
    assert kitchen.uow.commits == 1


async def test_owner_is_demoted_before_the_new_owner_is_promoted() -> None:
    kitchen = Kitchen()

    await kitchen.transfer(kitchen.owner, kitchen.member)

    assert kitchen.uow.role_changes == [(kitchen.owner.id, MEMBER), (kitchen.member.id, OWNER)]


async def test_transfer_locks_checks_reads_changes_roles_and_audits_after_commit() -> None:
    kitchen = Kitchen()

    await kitchen.transfer(kitchen.owner, kitchen.member)

    assert kitchen.uow.calls == [
        "lock_workspace",
        "get_role",
        "get_workspace",
        "get_role",
        "set_role",
        "set_role",
        "commit",
        "ownership_transferred",
    ]


async def test_transfer_is_audited_from_the_old_owner_to_the_new_one() -> None:
    kitchen = Kitchen()

    await kitchen.transfer(kitchen.owner, kitchen.member)

    assert kitchen.audit.recorded == [
        ("ownership_transferred", str(kitchen.id), str(kitchen.owner.id), str(kitchen.member.id))
    ]


async def test_transfer_to_oneself_changes_nothing_and_is_not_audited() -> None:
    kitchen = Kitchen()

    result = await kitchen.transfer(kitchen.owner, kitchen.owner)

    assert result == MyWorkspaceDTO(workspace=kitchen.workspace(), role=OWNER)
    assert kitchen.uow.calls == ["lock_workspace", "get_role", "get_workspace"]
    assert kitchen.uow.commits == 0
    assert kitchen.audit.recorded == []


@pytest.mark.parametrize("target", ["guest", "member"])
async def test_member_cannot_transfer_ownership_and_nothing_changes(target: str) -> None:
    kitchen = Kitchen()

    with pytest.raises(WorkspaceOwnerOnlyError):
        await kitchen.transfer(kitchen.member, getattr(kitchen, target))

    assert kitchen.uow.calls == ["lock_workspace", "get_role"]
    assert kitchen.roles() == (OWNER, MEMBER, MEMBER)
    assert kitchen.audit.recorded == []


async def test_owner_who_handed_over_after_the_access_check_cannot_hand_over_again() -> None:
    kitchen = Kitchen()
    kitchen.hand_over_behind_the_back(kitchen.guest)

    with pytest.raises(WorkspaceOwnerOnlyError):
        await kitchen.transfer(kitchen.owner, kitchen.member, seen_as=OWNER)

    assert kitchen.roles() == (MEMBER, MEMBER, OWNER)
    assert kitchen.uow.role_changes == []


async def test_member_who_became_owner_after_the_access_check_may_hand_over() -> None:
    kitchen = Kitchen()
    kitchen.hand_over_behind_the_back(kitchen.guest)

    result = await kitchen.transfer(kitchen.guest, kitchen.member, seen_as=MEMBER)

    assert result.role == MEMBER
    assert kitchen.roles() == (MEMBER, OWNER, MEMBER)


async def test_transfer_to_someone_outside_any_workspace_is_member_not_found() -> None:
    kitchen = Kitchen()

    with pytest.raises(MemberNotFoundError):
        await kitchen.transfer(kitchen.owner, kitchen.stranger)

    assert kitchen.uow.calls == ["lock_workspace", "get_role", "get_workspace", "get_role"]
    assert kitchen.roles() == (OWNER, MEMBER, MEMBER)
    assert kitchen.audit.recorded == []


async def test_transfer_to_a_member_of_another_workspace_is_member_not_found() -> None:
    kitchen = Kitchen()
    elsewhere = kitchen.add_workspace()
    kitchen.join(kitchen.stranger, MEMBER, elsewhere)

    with pytest.raises(MemberNotFoundError):
        await kitchen.transfer(kitchen.owner, kitchen.stranger)

    assert kitchen.uow.role_changes == []
    assert kitchen.role_of(kitchen.stranger) == MEMBER


async def test_transfer_by_someone_who_left_after_the_access_check_finds_nothing() -> None:
    kitchen = Kitchen()
    del kitchen.uow.membership_records[kitchen.member.id]

    with pytest.raises(WorkspaceNotFoundError):
        await kitchen.transfer(kitchen.member, kitchen.guest, seen_as=MEMBER)

    assert kitchen.uow.calls == ["lock_workspace", "get_role"]


async def test_transfer_in_a_deleted_workspace_finds_nothing() -> None:
    kitchen = Kitchen()
    del kitchen.uow.workspace_records[kitchen.id]

    with pytest.raises(WorkspaceNotFoundError):
        await kitchen.transfer(kitchen.owner, kitchen.member)

    assert kitchen.uow.calls == ["lock_workspace"]
    assert kitchen.roles() == (OWNER, MEMBER, MEMBER)
