import socket
import threading

import httpx
import pytest
from metrics_probe import free_port, sample, scrape

from app.core.config import MetricsSection, get_settings
from app.core.metrics import observe_http_request, start_metrics_server
from app.main import create_app, lifespan

ROUTE = "/metrics-test/{item_id}"


def _requests(method: str, status: str) -> float:
    return sample("http_requests_total", method=method, route=ROUTE, status=status)


def test_request_is_counted_with_its_exact_status() -> None:
    before, others = _requests("GET", "404"), _requests("GET", "200")

    observe_http_request("GET", ROUTE, 404, 0.01)

    assert _requests("GET", "404") - before == 1
    assert _requests("GET", "200") == others


def test_duration_is_recorded_in_seconds() -> None:
    labels = {"method": "PATCH", "route": ROUTE}
    total = sample("http_request_duration_seconds_sum", **labels)

    observe_http_request("PATCH", ROUTE, 200, 0.15)

    assert sample("http_request_duration_seconds_sum", **labels) - total == pytest.approx(0.15)
    assert sample("http_request_duration_seconds_bucket", **labels, le="0.1") == 0
    assert sample("http_request_duration_seconds_bucket", **labels, le="0.2") == 1


@pytest.mark.parametrize("goal", ["0.2", "0.5"])
def test_goals_are_bucket_bounds(goal: str) -> None:
    observe_http_request("PUT", ROUTE, 200, 0.001)

    labels = {"method": "PUT", "route": ROUTE, "le": goal}
    assert sample("http_request_duration_seconds_bucket", **labels) >= 1


@pytest.mark.parametrize("method", ["FOO", "get", "TRACE"])
def test_unknown_method_shares_one_label(method: str) -> None:
    before = _requests("OTHER", "405")

    observe_http_request(method, ROUTE, 405, 0.01)

    assert _requests("OTHER", "405") - before == 1
    assert _requests(method, "405") == 0


async def test_server_answers_until_it_is_stopped() -> None:
    port = free_port()
    threads = threading.active_count()

    stop = start_metrics_server(MetricsSection(), port)
    body = await scrape(port)
    stop()

    assert "http_requests_in_flight" in body
    assert threading.active_count() == threads
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0


def test_disabled_server_does_not_listen() -> None:
    port = free_port()

    stop = start_metrics_server(MetricsSection(enabled=False), port)

    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0
    stop()


def test_busy_port_is_named_in_the_error() -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]

        with pytest.raises(RuntimeError, match=rf"127\.0\.0\.1:{port}"):
            start_metrics_server(MetricsSection(), port)


async def test_api_serves_metrics_only_on_their_own_port(monkeypatch: pytest.MonkeyPatch) -> None:
    port = free_port()
    monkeypatch.setattr("app.main.configure_logging", lambda: None)
    monkeypatch.setenv("METRICS__ENABLED", "true")
    monkeypatch.setenv("METRICS__API_PORT", str(port))
    get_settings.cache_clear()
    app = create_app()

    async with lifespan(app):
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            public = await client.get("/metrics")
        body = await scrape(port)

    get_settings.cache_clear()
    assert public.status_code == 404
    assert 'http_requests_total{method="GET",route="<unmatched>",status="404"}' in body
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0
