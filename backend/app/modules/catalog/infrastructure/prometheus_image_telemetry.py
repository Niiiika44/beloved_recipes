from app.core.metrics import IMAGE_JOBS, IMAGE_PROCESSING
from app.modules.catalog.service.ports.image_telemetry import ImageOutcome


class PrometheusImageTelemetry:
    def attempt_finished(self, outcome: ImageOutcome, reason: str | None = None) -> None:
        IMAGE_JOBS.labels(outcome, reason or "").inc()

    def attempt_took(self, seconds: float) -> None:
        IMAGE_PROCESSING.observe(seconds)
