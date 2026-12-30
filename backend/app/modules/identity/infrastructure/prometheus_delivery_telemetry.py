from app.core.metrics import MAIL_JOBS
from app.modules.identity.domain.enums import EmailPurpose
from app.modules.identity.service.ports.delivery_telemetry import DeliveryOutcome


class PrometheusDeliveryTelemetry:
    def attempt_finished(self, purpose: EmailPurpose, outcome: DeliveryOutcome) -> None:
        MAIL_JOBS.labels(purpose.value, outcome).inc()
