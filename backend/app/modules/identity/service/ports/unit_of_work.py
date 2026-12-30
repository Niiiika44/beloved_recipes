from types import TracebackType
from typing import Protocol, Self

from app.modules.identity.service.ports.deleted_workspace_repository import (
    DeletedWorkspaceRepository,
)
from app.modules.identity.service.ports.email_job_repository import EmailJobRepository
from app.modules.identity.service.ports.invite_repository import InviteRepository
from app.modules.identity.service.ports.membership_repository import MembershipRepository
from app.modules.identity.service.ports.nickname_repository import NicknameRepository
from app.modules.identity.service.ports.password_repository import PasswordRepository
from app.modules.identity.service.ports.user_repository import UserRepository
from app.modules.identity.service.ports.workspace_repository import WorkspaceRepository


class UnitOfWork(Protocol):
    users: UserRepository
    nicknames: NicknameRepository
    passwords: PasswordRepository
    email_jobs: EmailJobRepository
    workspaces: WorkspaceRepository
    deleted_workspaces: DeletedWorkspaceRepository
    memberships: MembershipRepository
    invites: InviteRepository

    async def commit(self) -> None: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None: ...
