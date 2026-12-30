from collections.abc import Callable, Iterator
from typing import cast

from prometheus_client import REGISTRY, Counter, Gauge, Histogram, start_http_server
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import QueuePool

from app.core.config import Settings

KNOWN_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
OTHER_METHOD = "OTHER"

HTTP_REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.5, 5.0),
)
HTTP_IN_FLIGHT = Gauge("http_requests_in_flight", "HTTP requests in progress")

REDIS_OPERATION = Histogram(
    "redis_operation_seconds",
    "Redis operation duration, including the wait for a free connection",
    ["store"],
    buckets=(0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0),
)
REDIS_FAILURES = Counter("redis_failures_total", "Failed Redis operations", ["store", "reason"])

SECURITY_EVENTS = Counter("security_events_total", "Security events", ["event", "reason"])
AUDIT_EVENTS = Counter("audit_events_total", "Audit events", ["event"])
LIMIT_REJECTIONS = Counter(
    "limit_rejections_total", "Requests refused by a limit or a quota", ["kind", "name"]
)
IDEMPOTENCY_OUTCOMES = Counter(
    "idempotency_outcomes_total", "Requests that carried an Idempotency-Key", ["outcome"]
)

MAIL_JOBS = Counter("mail_jobs_total", "Finished attempts to send a letter", ["purpose", "outcome"])
IMAGE_JOBS = Counter("image_jobs_total", "Finished attempts to process", ["outcome", "reason"])
IMAGE_PROCESSING = Histogram(
    "image_processing_seconds",
    "Time from download to the stored result of one image",
    buckets=(0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 30.0, 60.0, 120.0),
)
QUEUE_PENDING = Gauge("queue_pending", "Jobs that are not finished yet", ["queue"])
QUEUE_OLDEST = Gauge("queue_oldest_seconds", "Age of the oldest job that is due", ["queue"])
WORKER_HEARTBEAT = Gauge(
    "worker_heartbeat_timestamp_seconds", "When the worker last began a cycle", ["worker"]
)


class DatabasePoolCollector(Collector):
    def __init__(self, engine: AsyncEngine, max_connections: int):
        self._engine = engine
        self._max_connections = max_connections

    def collect(self) -> Iterator[GaugeMetricFamily]:
        pool = cast(QueuePool, self._engine.pool)
        yield GaugeMetricFamily(
            "db_pool_connections_in_use",
            "Database connections taken from the pool",
            value=pool.checkedout(),
        )
        yield GaugeMetricFamily(
            "db_pool_connections_max",
            "Database connections the pool may open",
            value=self._max_connections,
        )


def observe_http_request(method: str, route: str, status: int, duration_seconds: float) -> None:
    known_method = method if method in KNOWN_METHODS else OTHER_METHOD
    HTTP_REQUESTS.labels(known_method, route, str(status)).inc()
    HTTP_DURATION.labels(known_method, route).observe(duration_seconds)


def start_metrics_server(settings: Settings, port: int, engine: AsyncEngine) -> Callable[[], None]:
    host = settings.metrics.host
    if not settings.metrics.enabled:
        return _nothing_to_stop
    try:
        server, thread = start_http_server(port, addr=host)
    except OSError as exc:
        raise RuntimeError(f"Metrics cannot be served on {host}:{port}: {exc}") from exc

    pool = DatabasePoolCollector(engine, settings.db.pool_size + settings.db.max_overflow)
    REGISTRY.register(pool)

    def stop() -> None:
        REGISTRY.unregister(pool)
        server.shutdown()
        server.server_close()
        thread.join()

    return stop


def _nothing_to_stop() -> None:
    return None
