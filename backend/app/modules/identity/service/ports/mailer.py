from typing import Protocol

from app.modules.identity.domain.enums import EmailPurpose


class Mailer(Protocol):
    async def send(
        self, recipient: str, recipient_name: str, purpose: EmailPurpose, link: str | None
    ) -> None: ...
