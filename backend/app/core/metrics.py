from collections.abc import Callable

from prometheus_client import Counter, Gauge, Histogram, start_http_server

from app.core.config import MetricsSection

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


def observe_http_request(method: str, route: str, status: int, duration_seconds: float) -> None:
    known_method = method if method in KNOWN_METHODS else OTHER_METHOD
    HTTP_REQUESTS.labels(known_method, route, str(status)).inc()
    HTTP_DURATION.labels(known_method, route).observe(duration_seconds)


def start_metrics_server(settings: MetricsSection, port: int) -> Callable[[], None]:
    if not settings.enabled:
        return _nothing_to_stop
    try:
        server, thread = start_http_server(port, addr=settings.host)
    except OSError as exc:
        raise RuntimeError(f"Metrics cannot be served on {settings.host}:{port}: {exc}") from exc

    def stop() -> None:
        server.shutdown()
        server.server_close()
        thread.join()

    return stop


def _nothing_to_stop() -> None:
    return None
