from typing import Protocol


class BreachedPasswordChecker(Protocol):
    async def is_breached(self, password: str) -> bool | None: ...
