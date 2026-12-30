import uuid

import pytest
from fakes import (
    WORKSPACE_CREATED_AT,
    FakeAudit,
    FakeEvents,
    FakeLimiter,
    FakeUnitOfWork,
    make_user,
)

from app.core.exceptions import (
    DependencyUnavailableError,
    NotAuthenticatedError,
    RateLimitedError,
    WorkspaceNotFoundError,
)
from app.modules.identity.domain.enums import WorkspaceRole, WorkspaceTheme
from app.modules.identity.domain.exceptions import (
    AlreadyInWorkspaceError,
    InvalidWorkspaceNameError,
    WorkspaceOwnerOnlyError,
)
from app.modules.identity.domain.limits import WORKSPACE_CREATE_LIMIT
from app.modules.identity.service.dto import (
    MembershipDTO,
    MyWorkspaceDTO,
    NewWorkspaceDTO,
    UserDTO,
    WorkspaceAccessDTO,
    WorkspaceChangesDTO,
    WorkspaceDTO,
    WorkspaceMemberDTO,
)
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.workspaces import (
    create_workspace,
    delete_workspace,
    get_workspace,
    list_members,
    update_workspace,
)

ELSEWHERE = MembershipDTO(
    workspace_id=uuid.UUID("01900000-0000-7000-8000-0000000000bb"),
    workspace_name="Elsewhere",
    role=WorkspaceRole.MEMBER,
)


class World:
    def __init__(
        self,
        *users: UserDTO,
        retry_after: int | None = None,
        failure: Exception | None = None,
    ) -> None:
        self.uow = FakeUnitOfWork(users)
        self.limiter = FakeLimiter(self.uow, retry_after=retry_after, failure=failure)
        self.events = FakeEvents()
        self.audit = FakeAudit(self.uow)

    async def create(
        self, user: UserDTO, name: str = "  Дом  ", theme: WorkspaceTheme = WorkspaceTheme.PINK
    ) -> MyWorkspaceDTO:
        return await create_workspace(
            user,
            NewWorkspaceDTO(name=name, theme=theme),
            self.uow,
            self.limiter,
            self.events,
            self.audit,
        )


def test_fake_audit_satisfies_the_port() -> None:
    audit: AuditEvents = FakeAudit()

    assert audit is not None


async def test_creator_becomes_owner_of_the_new_workspace() -> None:
    user = make_user(nickname="anna")
    world = World(user)

    created = await world.create(user)

    assert created == MyWorkspaceDTO(
        workspace=WorkspaceDTO(
            id=created.workspace.id,
            name="Дом",
            theme=WorkspaceTheme.PINK,
            created_at=WORKSPACE_CREATED_AT,
        ),
        role=WorkspaceRole.OWNER,
    )
    assert world.uow.membership_records[user.id] == MembershipDTO(
        workspace_id=created.workspace.id, workspace_name="Дом", role=WorkspaceRole.OWNER
    )
    assert world.uow.commits == 1


async def test_name_is_normalized_before_it_is_stored() -> None:
    user = make_user(nickname="anna")
    world = World(user)

    created = await world.create(user, name="  йва  ")

    assert created.workspace.name == "йва"
    assert world.uow.workspace_records[created.workspace.id].name == "йва"


async def test_creation_runs_checks_limit_and_writes_in_order() -> None:
    user = make_user(nickname="anna")
    world = World(user)

    await world.create(user)

    assert world.uow.calls == [
        "get_for_update",
        "get_by_user",
        "hit",
        "create_workspace",
        "add_membership",
        "commit",
        "workspace_created",
    ]


async def test_limit_is_counted_per_user_under_the_lock() -> None:
    user = make_user(nickname="anna")
    world = World(user)

    await world.create(user)

    assert world.limiter.hits == [(f"workspace_create:{user.id}", WORKSPACE_CREATE_LIMIT)]
    assert world.limiter.hit_inside_uow == [True]


async def test_creation_is_audited_after_commit_with_ids_only() -> None:
    user = make_user(nickname="anna")
    world = World(user)

    created = await world.create(user)

    assert world.audit.recorded == [("workspace_created", str(created.workspace.id), str(user.id))]
    assert world.events.recorded == []


async def test_member_of_another_workspace_keeps_the_limit() -> None:
    user = make_user(nickname="anna")
    world = World(user)
    world.uow.membership_records[user.id] = ELSEWHERE

    with pytest.raises(AlreadyInWorkspaceError):
        await world.create(user)

    assert world.limiter.hits == []
    assert world.uow.workspace_records == {}
    assert world.uow.commits == 0
    assert world.audit.recorded == []


async def test_rate_limited_creation_creates_nothing() -> None:
    user = make_user(nickname="anna")
    world = World(user, retry_after=3600)

    with pytest.raises(RateLimitedError) as excinfo:
        await world.create(user)

    assert excinfo.value.retry_after_seconds == 3600
    assert world.events.recorded == [("rate_limited", "workspace_create", "user")]
    assert world.uow.calls == ["get_for_update", "get_by_user", "hit"]
    assert world.uow.commits == 0
    assert world.uow.workspace_records == {}
    assert world.audit.recorded == []


async def test_limiter_failure_creates_nothing() -> None:
    user = make_user(nickname="anna")
    world = World(user, failure=DependencyUnavailableError("limiter is down"))

    with pytest.raises(DependencyUnavailableError):
        await world.create(user)

    assert world.uow.workspace_records == {}
    assert world.audit.recorded == []


async def test_user_deleted_after_authentication_is_rejected() -> None:
    ghost = make_user(nickname="anna")
    world = World()

    with pytest.raises(NotAuthenticatedError):
        await world.create(ghost)

    assert world.limiter.hits == []
    assert "create_workspace" not in world.uow.calls
    assert world.uow.commits == 0
    assert world.audit.recorded == []


async def test_membership_inserted_by_someone_else_is_rejected() -> None:
    user = make_user(nickname="anna")
    world = World(user)
    world.uow.membership_conflict = True

    with pytest.raises(AlreadyInWorkspaceError):
        await world.create(user)

    assert world.uow.commits == 0
    assert world.audit.recorded == []


@pytest.mark.parametrize("name", ["", "   ", "я" * 101, "Дом‮"])
async def test_invalid_name_is_rejected_before_anything_else(name: str) -> None:
    user = make_user(nickname="anna")
    world = World(user)

    with pytest.raises(InvalidWorkspaceNameError):
        await world.create(user, name=name)

    assert world.uow.calls == []
    assert world.limiter.hits == []


@pytest.mark.parametrize("theme", list(WorkspaceTheme))
async def test_theme_is_taken_from_the_request(theme: WorkspaceTheme) -> None:
    user = make_user(nickname="anna")
    world = World(user)

    created = await world.create(user, theme=theme)

    assert created.workspace.theme == theme


def _access(role: WorkspaceRole = WorkspaceRole.MEMBER) -> WorkspaceAccessDTO:
    return WorkspaceAccessDTO(workspace_id=uuid.uuid7(), user_id=uuid.uuid7(), role=role)


def _stored(uow: FakeUnitOfWork, workspace_id: uuid.UUID) -> WorkspaceDTO:
    workspace = WorkspaceDTO(
        id=workspace_id, name="Дом", theme=WorkspaceTheme.DARK, created_at=WORKSPACE_CREATED_AT
    )
    uow.workspace_records[workspace_id] = workspace
    return workspace


def _members(count: int) -> list[WorkspaceMemberDTO]:
    return [
        WorkspaceMemberDTO(
            user_id=uuid.uuid7(),
            nickname=f"cook_{index}",
            display_name=f"Cook {index}",
            avatar_url=None,
            role=WorkspaceRole.OWNER if index == 0 else WorkspaceRole.MEMBER,
            joined_at=WORKSPACE_CREATED_AT,
        )
        for index in range(count)
    ]


@pytest.mark.parametrize("role", list(WorkspaceRole))
async def test_workspace_is_returned_with_the_role_from_access(role: WorkspaceRole) -> None:
    access = _access(role)
    uow = FakeUnitOfWork()
    workspace = _stored(uow, access.workspace_id)

    found = await get_workspace(access, uow)

    assert found == MyWorkspaceDTO(workspace=workspace, role=role)
    assert uow.calls == ["get_workspace"]
    assert uow.commits == 0


async def test_workspace_deleted_after_the_access_check_is_not_found() -> None:
    uow = FakeUnitOfWork()

    with pytest.raises(WorkspaceNotFoundError):
        await get_workspace(_access(), uow)


async def test_members_are_listed_for_the_accessed_workspace() -> None:
    access = _access()
    uow = FakeUnitOfWork()
    members = _members(3)
    uow.member_rows[access.workspace_id] = members
    uow.member_rows[uuid.uuid7()] = _members(2)

    found = await list_members(access, uow)

    assert found == members
    assert uow.commits == 0


async def test_members_list_is_bounded_by_the_quota_plus_one() -> None:
    uow = FakeUnitOfWork()

    await list_members(_access(), uow)

    assert uow.member_limits == [11]


async def test_members_list_bound_follows_the_given_quota() -> None:
    access = _access()
    uow = FakeUnitOfWork()
    uow.member_rows[access.workspace_id] = _members(5)

    found = await list_members(access, uow, members_quota=2)

    assert uow.member_limits == [3]
    assert len(found) == 3


class Editing:
    def __init__(self, role: WorkspaceRole = WorkspaceRole.OWNER) -> None:
        self.access = _access(WorkspaceRole.MEMBER)
        self.uow = FakeUnitOfWork()
        self.audit = FakeAudit(self.uow)
        self.stored = _stored(self.uow, self.access.workspace_id)
        self.uow.membership_records[self.access.user_id] = MembershipDTO(
            workspace_id=self.access.workspace_id, workspace_name="Дом", role=role
        )

    async def update(
        self, name: str | None = None, theme: WorkspaceTheme | None = None
    ) -> MyWorkspaceDTO:
        return await update_workspace(
            self.access, WorkspaceChangesDTO(name=name, theme=theme), self.uow, self.audit
        )


async def test_name_alone_is_changed() -> None:
    editing = Editing()

    result = await editing.update(name="  Кухня  ")

    assert result.workspace.name == "Кухня"
    assert result.workspace.theme == WorkspaceTheme.DARK
    assert editing.uow.workspace_updates == [(editing.access.workspace_id, "Кухня", None)]
    assert editing.uow.commits == 1


async def test_theme_alone_is_changed() -> None:
    editing = Editing()

    result = await editing.update(theme=WorkspaceTheme.PINK)

    assert result.workspace.theme == WorkspaceTheme.PINK
    assert result.workspace.name == "Дом"
    assert editing.uow.workspace_updates == [
        (editing.access.workspace_id, None, WorkspaceTheme.PINK)
    ]


async def test_both_fields_are_changed_together() -> None:
    editing = Editing()

    result = await editing.update(name="Кухня", theme=WorkspaceTheme.PINK)

    assert (result.workspace.name, result.workspace.theme) == ("Кухня", WorkspaceTheme.PINK)
    assert editing.uow.workspace_updates == [
        (editing.access.workspace_id, "Кухня", WorkspaceTheme.PINK)
    ]


@pytest.mark.parametrize(
    ("name", "theme", "fields"),
    [
        ("Кухня", None, "name"),
        (None, WorkspaceTheme.PINK, "theme"),
        ("Кухня", WorkspaceTheme.PINK, "name,theme"),
        ("Кухня", WorkspaceTheme.DARK, "name"),
        ("Дом", WorkspaceTheme.PINK, "theme"),
    ],
    ids=["name", "theme", "both", "name_with_same_theme", "theme_with_same_name"],
)
async def test_audit_names_only_the_fields_that_changed(
    name: str | None, theme: WorkspaceTheme | None, fields: str
) -> None:
    editing = Editing()

    await editing.update(name=name, theme=theme)

    assert editing.audit.recorded == [
        ("workspace_updated", str(editing.access.workspace_id), str(editing.access.user_id), fields)
    ]


async def test_update_is_audited_after_commit() -> None:
    editing = Editing()

    await editing.update(name="Кухня")

    assert editing.uow.calls == [
        "lock_workspace",
        "get_role",
        "get_workspace",
        "update_workspace",
        "commit",
        "workspace_updated",
    ]


async def test_empty_changes_read_the_workspace_without_locking() -> None:
    editing = Editing()

    result = await editing.update()

    assert result == MyWorkspaceDTO(workspace=editing.stored, role=WorkspaceRole.MEMBER)
    assert editing.uow.calls == ["get_workspace"]
    assert editing.audit.recorded == []


@pytest.mark.parametrize(
    ("name", "theme"),
    [("Дом", None), ("  Дом  ", None), (None, WorkspaceTheme.DARK), ("Дом", WorkspaceTheme.DARK)],
    ids=["same_name", "same_name_with_spaces", "same_theme", "same_both"],
)
async def test_same_values_change_nothing(name: str | None, theme: WorkspaceTheme | None) -> None:
    editing = Editing()

    result = await editing.update(name=name, theme=theme)

    assert result.workspace == editing.stored
    assert editing.uow.workspace_updates == []
    assert editing.uow.commits == 0
    assert editing.audit.recorded == []


async def test_role_is_read_fresh_under_the_lock() -> None:
    editing = Editing(role=WorkspaceRole.OWNER)

    result = await editing.update(name="Кухня")

    assert editing.access.role == WorkspaceRole.MEMBER
    assert result.role == WorkspaceRole.OWNER


async def test_member_who_left_cannot_edit() -> None:
    editing = Editing()
    del editing.uow.membership_records[editing.access.user_id]

    with pytest.raises(WorkspaceNotFoundError):
        await editing.update(name="Кухня")

    assert editing.uow.workspace_updates == []
    assert editing.audit.recorded == []


async def test_deleted_workspace_cannot_be_edited() -> None:
    editing = Editing()
    del editing.uow.workspace_records[editing.access.workspace_id]

    with pytest.raises(WorkspaceNotFoundError):
        await editing.update(theme=WorkspaceTheme.PINK)

    assert editing.uow.calls == ["lock_workspace"]


async def test_invalid_name_is_rejected_before_locking() -> None:
    editing = Editing()

    with pytest.raises(InvalidWorkspaceNameError):
        await editing.update(name="   ")

    assert editing.uow.calls == []


class Deletion:
    def __init__(
        self,
        role: WorkspaceRole = WorkspaceRole.OWNER,
        seen_as: WorkspaceRole = WorkspaceRole.OWNER,
    ) -> None:
        self.access = _access(seen_as)
        self.uow = FakeUnitOfWork()
        self.audit = FakeAudit(self.uow)
        self.stored = _stored(self.uow, self.access.workspace_id)
        self.uow.membership_records[self.access.user_id] = MembershipDTO(
            workspace_id=self.access.workspace_id, workspace_name="Дом", role=role
        )
        self.neighbour = _stored(self.uow, uuid.uuid7())
        self.uow.membership_records[uuid.uuid7()] = MembershipDTO(
            workspace_id=self.neighbour.id, workspace_name="Дом", role=WorkspaceRole.OWNER
        )

    async def delete(self) -> None:
        await delete_workspace(self.access, self.uow, self.audit)

    def remaining(self) -> list[uuid.UUID]:
        return list(self.uow.workspace_records)


async def test_owner_deletes_the_workspace_and_others_stay() -> None:
    deletion = Deletion()

    await deletion.delete()

    assert deletion.remaining() == [deletion.neighbour.id]
    assert deletion.uow.deletion_notes == {deletion.access.workspace_id: False}
    assert deletion.uow.commits == 1


async def test_deletion_locks_checks_the_role_deletes_and_audits_after_commit() -> None:
    deletion = Deletion()

    await deletion.delete()

    assert deletion.uow.calls == [
        "lock_workspace",
        "get_role",
        "delete_workspace",
        "note_deletion",
        "commit",
        "workspace_deleted",
    ]


async def test_deletion_is_audited_as_the_owners_act() -> None:
    deletion = Deletion()

    await deletion.delete()

    assert deletion.audit.recorded == [
        ("workspace_deleted", str(deletion.access.workspace_id), str(deletion.access.user_id))
    ]


async def test_member_cannot_delete_and_nothing_changes() -> None:
    deletion = Deletion(role=WorkspaceRole.MEMBER, seen_as=WorkspaceRole.MEMBER)

    with pytest.raises(WorkspaceOwnerOnlyError):
        await deletion.delete()

    assert deletion.uow.calls == ["lock_workspace", "get_role"]
    assert len(deletion.remaining()) == 2
    assert deletion.audit.recorded == []


async def test_owner_who_handed_over_after_the_access_check_cannot_delete() -> None:
    deletion = Deletion(role=WorkspaceRole.MEMBER, seen_as=WorkspaceRole.OWNER)

    with pytest.raises(WorkspaceOwnerOnlyError):
        await deletion.delete()

    assert len(deletion.remaining()) == 2


async def test_member_who_became_owner_after_the_access_check_may_delete() -> None:
    deletion = Deletion(role=WorkspaceRole.OWNER, seen_as=WorkspaceRole.MEMBER)

    await deletion.delete()

    assert deletion.remaining() == [deletion.neighbour.id]


async def test_member_who_left_after_the_access_check_cannot_delete() -> None:
    deletion = Deletion()
    del deletion.uow.membership_records[deletion.access.user_id]

    with pytest.raises(WorkspaceNotFoundError):
        await deletion.delete()

    assert deletion.uow.calls == ["lock_workspace", "get_role"]
    assert len(deletion.remaining()) == 2


async def test_deleted_workspace_cannot_be_deleted_again() -> None:
    deletion = Deletion()
    del deletion.uow.workspace_records[deletion.access.workspace_id]

    with pytest.raises(WorkspaceNotFoundError):
        await deletion.delete()

    assert deletion.uow.calls == ["lock_workspace"]
    assert deletion.audit.recorded == []
