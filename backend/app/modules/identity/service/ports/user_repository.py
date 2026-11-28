from typing import Protocol
from uuid import UUID

from app.modules.identity.domain.enums import IdentityProvider
from app.modules.identity.service.dto import MembershipDTO, UserDTO


class UserRepository(Protocol):
    async def get(self, user_id: UUID) -> UserDTO | None: ...

    async def get_for_update(self, user_id: UUID) -> UserDTO | None: ...

    async def get_membership(self, user_id: UUID) -> MembershipDTO | None: ...

    async def create(
        self,
        email: str,
        display_name: str,
        avatar_url: str | None = None,
        email_verified: bool = False,
    ) -> UUID | None: ...

    async def find_by_email(self, email: str) -> UserDTO | None: ...

    async def find_by_identity(
        self, provider: IdentityProvider, subject: str
    ) -> UserDTO | None: ...

    async def get_identity_subject(
        self, user_id: UUID, provider: IdentityProvider
    ) -> str | None: ...

    async def link_identity(
        self, user_id: UUID, provider: IdentityProvider, subject: str
    ) -> None: ...

    async def unlink_identity(self, user_id: UUID, provider: IdentityProvider) -> None: ...

    async def update_profile(
        self, user_id: UUID, email: str, display_name: str, avatar_url: str | None
    ) -> None: ...

    async def mark_email_verified(self, user_id: UUID) -> None: ...

    async def bump_credentials_version(self, user_id: UUID) -> int: ...
