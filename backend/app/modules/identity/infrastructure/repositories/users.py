from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.domain.enums import IdentityProvider
from app.modules.identity.infrastructure.models import Membership, User, UserIdentity, Workspace
from app.modules.identity.service.dto import MembershipDTO, UserDTO


class SqlUserRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def get(self, user_id: UUID) -> UserDTO | None:
        return await self._fetch(user_id, for_update=False)

    async def get_for_update(self, user_id: UUID) -> UserDTO | None:
        return await self._fetch(user_id, for_update=True)

    def _to_dto(self, user: User | None) -> UserDTO | None:
        if user is None:
            return None
        return UserDTO(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            avatar_url=user.avatar_url,
            nickname=user.nickname,
            email_verified_at=user.email_verified_at,
            credentials_version=user.credentials_version,
        )

    async def _fetch(self, user_id: UUID, *, for_update: bool) -> UserDTO | None:
        query = select(User).where(User.id == user_id)
        if for_update:
            query = query.with_for_update()
        result = await self._session.execute(query)
        user = result.scalar_one_or_none()
        return self._to_dto(user)

    async def get_membership(self, user_id: UUID) -> MembershipDTO | None:
        query = (
            select(Membership.workspace_id, Membership.role, Workspace.name)
            .join(Workspace, onclause=Workspace.id == Membership.workspace_id)
            .where(Membership.user_id == user_id)
        )
        result = await self._session.execute(query)
        membership = result.one_or_none()
        if membership is None:
            return None
        return MembershipDTO(
            workspace_id=membership.workspace_id,
            workspace_name=membership.name,
            role=membership.role,
        )

    async def create(
        self,
        email: str,
        display_name: str,
        avatar_url: str | None = None,
        email_verified: bool = False,
    ) -> UUID | None:
        query = (
            insert(User)
            .values(
                email=email,
                display_name=display_name,
                avatar_url=avatar_url,
                email_verified_at=func.now() if email_verified else None,
            )
            .on_conflict_do_nothing(index_elements=[func.lower(User.email)])
            .returning(User.id)
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    async def find_by_email(self, email: str) -> UserDTO | None:
        query = select(User).where(func.lower(User.email) == func.lower(email))
        result = await self._session.execute(query)
        user = result.scalar_one_or_none()
        return self._to_dto(user)

    async def find_by_identity(self, provider: IdentityProvider, subject: str) -> UserDTO | None:
        query = (
            select(User)
            .join(UserIdentity, onclause=User.id == UserIdentity.user_id)
            .where(UserIdentity.provider == provider, UserIdentity.subject == subject)
        )
        result = await self._session.execute(query)
        user = result.scalar_one_or_none()
        return self._to_dto(user)

    async def get_identity_subject(self, user_id: UUID, provider: IdentityProvider) -> str | None:
        query = select(UserIdentity.subject).where(
            UserIdentity.user_id == user_id, UserIdentity.provider == provider
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    async def link_identity(self, user_id: UUID, provider: IdentityProvider, subject: str) -> None:
        query = (
            insert(UserIdentity)
            .values(user_id=user_id, provider=provider, subject=subject, updated_at=func.now())
            .on_conflict_do_update(
                index_elements=["user_id", "provider"],
                set_={"updated_at": func.now(), "subject": subject},
            )
        )
        await self._session.execute(query)

    async def unlink_identity(self, user_id: UUID, provider: IdentityProvider) -> None:
        query = delete(UserIdentity).where(
            UserIdentity.user_id == user_id, UserIdentity.provider == provider
        )
        await self._session.execute(query)

    async def update_profile(
        self, user_id: UUID, email: str, display_name: str, avatar_url: str | None
    ) -> None:
        query = (
            update(User)
            .where(User.id == user_id)
            .values(email=email, display_name=display_name, avatar_url=avatar_url)
        )
        await self._session.execute(query)

    async def mark_email_verified(self, user_id: UUID) -> None:
        query = (
            update(User)
            .where(User.id == user_id, User.email_verified_at.is_(None))
            .values(email_verified_at=func.now())
        )
        await self._session.execute(query)

    async def bump_credentials_version(self, user_id: UUID) -> int:
        query = (
            update(User)
            .where(User.id == user_id)
            .values(credentials_version=User.credentials_version + 1)
            .returning(User.credentials_version)
        )
        result = await self._session.execute(query)
        return result.scalar_one()
