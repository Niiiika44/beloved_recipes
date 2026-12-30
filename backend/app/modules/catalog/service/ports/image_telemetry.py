from typing import Literal, Protocol

ImageOutcome = Literal["ready", "skipped", "retry", "failed"]


class ImageTelemetry(Protocol):
    def attempt_finished(self, outcome: ImageOutcome, reason: str | None = None) -> None: ...

    def attempt_took(self, seconds: float) -> None: ...
