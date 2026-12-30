from typing import Literal, Protocol

from app.modules.identity.domain.enums import EmailPurpose

DeliveryOutcome = Literal["sent", "skipped", "retry", "failed"]


class DeliveryTelemetry(Protocol):
    def attempt_finished(self, purpose: EmailPurpose, outcome: DeliveryOutcome) -> None: ...
