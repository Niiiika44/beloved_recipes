from collections.abc import Generator
from contextlib import contextmanager
from uuid import UUID

from opentelemetry import trace
from opentelemetry.trace import StatusCode

from app.core.metrics import MAIL_JOBS
from app.modules.identity.domain.enums import EmailPurpose
from app.modules.identity.service.ports.delivery_telemetry import DeliveryOutcome


class InstrumentedDeliveryTelemetry:
    @contextmanager
    def job(self, job_id: UUID, purpose: EmailPurpose) -> Generator[None]:
        attributes = {"job.id": str(job_id), "job.purpose": purpose.value}
        with trace.get_tracer(__name__).start_as_current_span(
            "mail.deliver", attributes=attributes
        ):
            yield

    def attempt_finished(self, purpose: EmailPurpose, outcome: DeliveryOutcome) -> None:
        MAIL_JOBS.labels(purpose.value, outcome).inc()
        if outcome in ("retry", "failed"):
            trace.get_current_span().set_status(StatusCode.ERROR)
