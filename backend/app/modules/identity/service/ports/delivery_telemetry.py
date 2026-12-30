from contextlib import AbstractContextManager
from typing import Literal, Protocol
from uuid import UUID

from app.modules.identity.domain.enums import EmailPurpose

DeliveryOutcome = Literal["sent", "skipped", "retry", "failed"]


class DeliveryTelemetry(Protocol):
    def job(self, job_id: UUID, purpose: EmailPurpose) -> AbstractContextManager[None]: ...

    def attempt_finished(self, purpose: EmailPurpose, outcome: DeliveryOutcome) -> None: ...
