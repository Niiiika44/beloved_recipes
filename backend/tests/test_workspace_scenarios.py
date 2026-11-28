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

from app.core.exceptions import DependencyUnavailableError, NotAuthenticatedError, RateLimitedError
from app.modules.identity.domain.enums import WorkspaceRole, WorkspaceTheme
from app.modules.identity.domain.exceptions import (
    AlreadyInWorkspaceError,
    InvalidWorkspaceNameError,
)
from app.modules.identity.domain.limits import WORKSPACE_CREATE_LIMIT
from app.modules.identity.service.dto import (
    MembershipDTO,
    MyWorkspaceDTO,
    NewWorkspaceDTO,
    UserDTO,
    WorkspaceDTO,
)
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.workspaces import create_workspace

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
