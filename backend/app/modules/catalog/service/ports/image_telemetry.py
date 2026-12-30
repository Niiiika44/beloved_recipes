from contextlib import AbstractContextManager
from typing import Literal, Protocol
from uuid import UUID

ImageOutcome = Literal["ready", "skipped", "retry", "failed"]


class ImageTelemetry(Protocol):
    def job(self, image_id: UUID) -> AbstractContextManager[None]: ...

    def attempt_finished(self, outcome: ImageOutcome, reason: str | None = None) -> None: ...

    def attempt_took(self, seconds: float) -> None: ...
