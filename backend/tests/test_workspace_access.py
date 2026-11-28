import uuid

import pytest
from fakes import FakeUnitOfWork, make_user

from app.core.exceptions import NotFoundError
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.domain.exceptions import WorkspaceNotFoundError
from app.modules.identity.service.dto import MembershipDTO, WorkspaceAccessDTO
from app.modules.identity.service.workspace_access import resolve_access

WORKSPACE_ID = uuid.UUID("01900000-0000-7000-8000-0000000000aa")
OTHER_ID = uuid.UUID("01900000-0000-7000-8000-0000000000bb")


def _member(role: WorkspaceRole, workspace_id: uuid.UUID = WORKSPACE_ID) -> MembershipDTO:
    return MembershipDTO(workspace_id=workspace_id, workspace_name="Дом", role=role)


@pytest.mark.parametrize("role", list(WorkspaceRole))
async def test_member_gets_access_with_their_role(role: WorkspaceRole) -> None:
    user = make_user(nickname="anna")
    uow = FakeUnitOfWork([user], {user.id: _member(role)})

    access = await resolve_access(user, WORKSPACE_ID, uow)

    assert access == WorkspaceAccessDTO(workspace_id=WORKSPACE_ID, user_id=user.id, role=role)


async def test_user_without_workspace_gets_not_found() -> None:
    user = make_user(nickname="anna")
    uow = FakeUnitOfWork([user])

    with pytest.raises(WorkspaceNotFoundError):
        await resolve_access(user, WORKSPACE_ID, uow)


async def test_member_of_another_workspace_gets_not_found() -> None:
    user = make_user(nickname="anna")
    uow = FakeUnitOfWork([user], {user.id: _member(WorkspaceRole.OWNER, OTHER_ID)})

    with pytest.raises(WorkspaceNotFoundError):
        await resolve_access(user, WORKSPACE_ID, uow)


def test_missing_access_is_not_found_rather_than_forbidden() -> None:
    error = WorkspaceNotFoundError()

    assert isinstance(error, NotFoundError)
    assert error.code == "workspace_not_found"


async def test_access_is_read_in_one_query_without_commit() -> None:
    user = make_user(nickname="anna")
    uow = FakeUnitOfWork([user], {user.id: _member(WorkspaceRole.MEMBER)})

    await resolve_access(user, WORKSPACE_ID, uow)

    assert uow.calls == ["get_role"]
    assert uow.commits == 0
    assert uow.active is False
