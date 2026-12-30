from sqlalchemy.ext.asyncio import AsyncSession

from app.core.uow import SqlAlchemyUnitOfWorkBase
from app.modules.identity.infrastructure.repositories.deleted_workspaces import (
    SqlDeletedWorkspaceRepository,
)
from app.modules.identity.infrastructure.repositories.email_jobs import SqlEmailJobRepository
from app.modules.identity.infrastructure.repositories.invites import SqlInviteRepository
from app.modules.identity.infrastructure.repositories.memberships import SqlMembershipRepository
from app.modules.identity.infrastructure.repositories.nicknames import SqlNicknameRepository
from app.modules.identity.infrastructure.repositories.passwords import SqlPasswordRepository
from app.modules.identity.infrastructure.repositories.users import SqlUserRepository
from app.modules.identity.infrastructure.repositories.workspaces import SqlWorkspaceRepository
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


class SqlAlchemyUnitOfWork(SqlAlchemyUnitOfWorkBase):
    users: UserRepository
    nicknames: NicknameRepository
    passwords: PasswordRepository
    email_jobs: EmailJobRepository
    workspaces: WorkspaceRepository
    deleted_workspaces: DeletedWorkspaceRepository
    memberships: MembershipRepository
    invites: InviteRepository

    def _bind(self, session: AsyncSession) -> None:
        self.users = SqlUserRepository(session)
        self.nicknames = SqlNicknameRepository(session)
        self.passwords = SqlPasswordRepository(session)
        self.email_jobs = SqlEmailJobRepository(session)
        self.workspaces = SqlWorkspaceRepository(session)
        self.deleted_workspaces = SqlDeletedWorkspaceRepository(session)
        self.memberships = SqlMembershipRepository(session)
        self.invites = SqlInviteRepository(session)
