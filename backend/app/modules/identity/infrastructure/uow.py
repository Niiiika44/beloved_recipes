from types import TracebackType
from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.modules.identity.infrastructure.repositories.email_jobs import SqlEmailJobRepository
from app.modules.identity.infrastructure.repositories.invites import SqlInviteRepository
from app.modules.identity.infrastructure.repositories.memberships import SqlMembershipRepository
from app.modules.identity.infrastructure.repositories.nicknames import SqlNicknameRepository
from app.modules.identity.infrastructure.repositories.passwords import SqlPasswordRepository
from app.modules.identity.infrastructure.repositories.users import SqlUserRepository
from app.modules.identity.infrastructure.repositories.workspaces import SqlWorkspaceRepository
from app.modules.identity.service.ports.email_job_repository import EmailJobRepository
from app.modules.identity.service.ports.invite_repository import InviteRepository
from app.modules.identity.service.ports.membership_repository import MembershipRepository
from app.modules.identity.service.ports.nickname_repository import NicknameRepository
from app.modules.identity.service.ports.password_repository import PasswordRepository
from app.modules.identity.service.ports.user_repository import UserRepository
from app.modules.identity.service.ports.workspace_repository import WorkspaceRepository


class SqlAlchemyUnitOfWork:
    users: UserRepository
    nicknames: NicknameRepository
    passwords: PasswordRepository
    email_jobs: EmailJobRepository
    workspaces: WorkspaceRepository
    memberships: MembershipRepository
    invites: InviteRepository
    _session: AsyncSession
    _committed: bool

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory

    async def __aenter__(self) -> Self:
        self._session = self._session_factory()
        self.users = SqlUserRepository(self._session)
        self.nicknames = SqlNicknameRepository(self._session)
        self.passwords = SqlPasswordRepository(self._session)
        self.email_jobs = SqlEmailJobRepository(self._session)
        self.workspaces = SqlWorkspaceRepository(self._session)
        self.memberships = SqlMembershipRepository(self._session)
        self.invites = SqlInviteRepository(self._session)
        self._committed = False
        return self

    async def commit(self) -> None:
        await self._session.commit()
        self._committed = True

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        try:
            if not self._committed:
                await self._session.rollback()
        finally:
            await self._session.close()
