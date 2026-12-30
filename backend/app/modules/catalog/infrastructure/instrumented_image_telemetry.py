from collections.abc import Generator
from contextlib import contextmanager
from uuid import UUID

from opentelemetry import trace
from opentelemetry.trace import StatusCode

from app.core.metrics import IMAGE_JOBS, IMAGE_PROCESSING
from app.modules.catalog.service.ports.image_telemetry import ImageOutcome


class InstrumentedImageTelemetry:
    @contextmanager
    def job(self, image_id: UUID) -> Generator[None]:
        with trace.get_tracer(__name__).start_as_current_span(
            "image.process", attributes={"job.id": str(image_id)}
        ):
            yield

    def attempt_finished(self, outcome: ImageOutcome, reason: str | None = None) -> None:
        IMAGE_JOBS.labels(outcome, reason or "").inc()
        if outcome in ("retry", "failed"):
            trace.get_current_span().set_status(StatusCode.ERROR)

    def attempt_took(self, seconds: float) -> None:
        IMAGE_PROCESSING.observe(seconds)
