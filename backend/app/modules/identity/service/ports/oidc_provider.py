from typing import Protocol

from app.modules.identity.service.dto import OidcIdentityDTO, ProviderRejectionDTO


class OidcProvider(Protocol):
    def authorization_url(self, state: str, nonce: str, code_challenge: str) -> str: ...

    async def exchange_code(
        self, code: str, code_verifier: str
    ) -> OidcIdentityDTO | ProviderRejectionDTO: ...
