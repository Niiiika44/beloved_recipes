import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from metrics_probe import free_port
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import Decision
from opentelemetry.trace import SpanContext, SpanKind, Status, StatusCode
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db import get_engine, get_session_factory
from app.core.redis import get_redis
from app.core.tracing import AllowlistExporter, RootSampler, add_trace_ids, instrument_requests
from app.main import create_app, lifespan
from app.modules.catalog.infrastructure.instrumented_image_telemetry import (
    InstrumentedImageTelemetry,
)
from app.modules.catalog.infrastructure.s3_object_storage import S3ObjectStorage
from app.modules.identity.domain.enums import EmailPurpose
from app.modules.identity.infrastructure.instrumented_delivery_telemetry import (
    InstrumentedDeliveryTelemetry,
)
from app.modules.identity.infrastructure.repositories.email_jobs import SqlEmailJobRepository

pytestmark = pytest.mark.asyncio(loop_scope="module")

CLIENT_IP = "198.51.100.7"
FOREIGN_TRACE = "0af7651916cd43dd8448eb211c80319c"


class Outside:
    def __init__(self) -> None:
        self.requests: list[str] = []
        self.port = 0

    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.requests.append((await reader.readuntil(b"\r\n\r\n")).decode().lower())
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 0\r\nconnection: close\r\n\r\n")
        await writer.drain()
        writer.close()


@pytest.fixture(scope="module")
def outside() -> Outside:
    return Outside()


def _add_probes(app: FastAPI, outside: Outside) -> None:
    @app.get("/probe/sql-error")
    async def sql_error() -> None:
        query = text("SELECT CAST(:number AS integer), CAST(:email AS text)")
        async with get_engine().connect() as connection:
            await connection.execute(query, {"number": "SECRETNUMBER", "email": "SECRETMAIL"})

    @app.get("/probe/outside")
    async def call_outside() -> None:
        async with httpx.AsyncClient() as client:
            await client.get(f"http://127.0.0.1:{outside.port}/range/SECR1")

    @app.get("/probe/upload-link")
    async def upload_link(request: Request) -> str:
        state = request.app.state
        storage = S3ObjectStorage(state.storage_client, state.storage_signing_client, "recipes")
        return (await storage.presign_upload("uploads/SECRETKEY", 10, timedelta(minutes=1))).url

    @app.get("/probe/storage")
    async def storage_down(request: Request) -> None:
        state = request.app.state
        storage = S3ObjectStorage(state.storage_client, state.storage_signing_client, "recipes")
        await storage.size_of("uploads/SECRETKEY")

    @app.get("/probe/log")
    async def log_fields() -> dict[str, Any]:
        return dict(add_trace_ids(None, "info", {}))


@pytest.fixture(scope="module")
def memory() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def traced_app(
    migrated_schema: None,
    _point_redis_at_container: None,
    memory: InMemorySpanExporter,
    outside: Outside,
) -> AsyncIterator[FastAPI]:
    server = await asyncio.start_server(outside.answer, "127.0.0.1", 0)
    outside.port = server.sockets[0].getsockname()[1]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.core.tracing.OTLPSpanExporter", lambda **_: memory)
        patch.setattr("app.main.configure_logging", lambda: None)
        patch.setenv("TRACING__ENABLED", "true")
        patch.setenv("STORAGE__ENDPOINT_URL", f"http://127.0.0.1:{free_port()}")
        for cached in (get_settings, get_engine, get_session_factory, get_redis):
            cached.cache_clear()
        app = create_app()
        _add_probes(app, outside)
        async with lifespan(app):
            await get_redis().flushdb()
            yield app
    get_settings.cache_clear()
    server.close()
    await server.wait_closed()


def _finished(memory: InMemorySpanExporter) -> list[ReadableSpan]:
    provider = trace.get_tracer_provider()
    assert isinstance(provider, TracerProvider)
    provider.force_flush()
    return list(memory.get_finished_spans())


@pytest.fixture
def spans(traced_app: FastAPI, memory: InMemorySpanExporter) -> None:
    _finished(memory)
    memory.clear()


async def _request(
    app: FastAPI, memory: InMemorySpanExporter, method: str, path: str, **options: Any
) -> tuple[httpx.Response, list[ReadableSpan]]:
    transport = httpx.ASGITransport(app, raise_app_exceptions=False, client=(CLIENT_IP, 5000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.request(method, path, **options)
    return response, _finished(memory)


def _dump(spans: list[ReadableSpan]) -> str:
    return "".join(span.to_json() for span in spans)


def _server(spans: list[ReadableSpan]) -> ReadableSpan:
    [server] = [span for span in spans if span.kind is SpanKind.SERVER]
    return server


@pytest.mark.usefixtures("spans")
async def test_login_is_one_trace_through_redis_and_postgres(
    traced_app: FastAPI, memory: InMemorySpanExporter
) -> None:
    response, spans = await _request(
        traced_app,
        memory,
        "POST",
        "/api/v1/auth/login",
        json={"email": "SECRETMAIL@example.org", "password": "SECRET wrong horse"},
        headers={"X-Request-ID": "login-1", "User-Agent": "SECRETAGENT"},
    )

    server = _server(spans)
    systems = [(span.attributes or {}).get("db.system") for span in spans]
    assert response.status_code == 401
    assert server.name == "POST /api/v1/auth/login"
    assert dict(server.attributes or {}) == {
        "http.method": "POST",
        "http.route": "/api/v1/auth/login",
        "http.status_code": 401,
        "net.peer.ip": CLIENT_IP,
        "request.id": "login-1",
    }
    assert "redis" in systems
    assert "postgresql" in systems
    assert len({span.context.trace_id for span in spans if span.context}) == 1
    assert all(span.parent for span in spans if span is not server)
    assert "SECRET" not in _dump(spans).upper().replace("SECRET_", "")


@pytest.mark.usefixtures("spans")
async def test_client_address_is_only_on_the_request(
    traced_app: FastAPI, memory: InMemorySpanExporter
) -> None:
    _, spans = await _request(traced_app, memory, "GET", "/probe/outside")

    holders = [span.kind for span in spans if "net.peer.ip" in (span.attributes or {})]
    assert len(spans) == 2
    assert holders == [SpanKind.SERVER]


@pytest.mark.usefixtures("spans")
@pytest.mark.parametrize(
    ("path", "status"),
    [
        (f"/api/v1/auth/google/callback?code=SECRETCODE&state={'SECRET' + 'x' * 37}", 303),
        (f"/api/v1/workspaces/{uuid.uuid7()}/recipes?q=SECRETSEARCH", 401),
        ("/SECRETPATH?token=SECRETTOKEN", 404),
        ("/probe/sql-error", 500),
        ("/probe/outside", 200),
        ("/probe/upload-link", 200),
        ("/probe/storage", 503),
    ],
)
async def test_values_never_reach_the_trace(
    traced_app: FastAPI, memory: InMemorySpanExporter, path: str, status: int
) -> None:
    response, spans = await _request(traced_app, memory, "GET", path)

    dump = _dump(spans)
    assert response.status_code == status
    assert spans
    assert "SECR" not in dump
    assert "X-Amz" not in dump


@pytest.mark.usefixtures("spans")
async def test_failed_query_keeps_only_the_type_of_the_error(
    traced_app: FastAPI, memory: InMemorySpanExporter
) -> None:
    _, spans = await _request(traced_app, memory, "GET", "/probe/sql-error")

    failed = [span for span in spans if span.status.status_code is StatusCode.ERROR]
    events = [dict(event.attributes or {}) for span in spans for event in span.events]
    assert failed
    assert all(span.status.description is None for span in failed)
    assert events
    assert all(set(event) == {"exception.type"} for event in events)


@pytest.mark.usefixtures("spans")
async def test_storage_call_is_a_span_without_its_key(
    traced_app: FastAPI, memory: InMemorySpanExporter
) -> None:
    _, spans = await _request(traced_app, memory, "GET", "/probe/storage")

    [storage] = [span for span in spans if span.name == "storage.size_of"]
    assert storage.parent is not None
    assert storage.status.status_code is StatusCode.ERROR
    assert dict(storage.attributes or {}) == {}


@pytest.mark.usefixtures("spans")
async def test_trace_of_a_client_is_not_continued(
    traced_app: FastAPI, memory: InMemorySpanExporter
) -> None:
    header = f"00-{FOREIGN_TRACE}-b7ad6b7169203331-01"

    _, spans = await _request(
        traced_app, memory, "GET", "/api/v1/users/me", headers={"traceparent": header}
    )

    assert _server(spans).parent is None
    assert FOREIGN_TRACE not in _dump(spans)


@pytest.mark.usefixtures("spans")
async def test_our_trace_is_not_sent_outside(
    traced_app: FastAPI, memory: InMemorySpanExporter, outside: Outside
) -> None:
    outside.requests.clear()

    _, spans = await _request(traced_app, memory, "GET", "/probe/outside")

    assert [span.kind for span in spans] == [SpanKind.CLIENT, SpanKind.SERVER]
    assert len(outside.requests) == 1
    assert "traceparent" not in outside.requests[0]


@pytest.mark.usefixtures("spans")
@pytest.mark.parametrize("path", ["/healthz", "/readyz"])
async def test_probes_leave_no_trace(
    traced_app: FastAPI, memory: InMemorySpanExporter, path: str
) -> None:
    response, spans = await _request(traced_app, memory, "GET", path)

    assert response.status_code == 200
    assert spans == []


@pytest.mark.usefixtures("spans")
async def test_client_cannot_hide_by_naming_a_probe(
    traced_app: FastAPI, memory: InMemorySpanExporter
) -> None:
    _, spans = await _request(traced_app, memory, "GET", "/api/v1/users/me/readyz?x=/healthz")

    assert len(spans) == 1


async def _poll() -> None:
    async with get_session_factory()() as session:
        await SqlEmailJobRepository(session).queue_state()


@pytest.mark.usefixtures("spans")
async def test_polling_an_empty_queue_leaves_no_trace(memory: InMemorySpanExporter) -> None:
    await _poll()

    assert _finished(memory) == []


@pytest.mark.usefixtures("spans")
async def test_letter_is_a_trace_with_its_queries(memory: InMemorySpanExporter) -> None:
    telemetry, job_id = InstrumentedDeliveryTelemetry(), uuid.uuid7()

    with telemetry.job(job_id, EmailPurpose.PASSWORD_RESET):
        await _poll()
        telemetry.attempt_finished(EmailPurpose.PASSWORD_RESET, "sent")

    spans = _finished(memory)
    [root] = [span for span in spans if span.parent is None]
    assert root.name == "mail.deliver"
    assert dict(root.attributes or {}) == {"job.id": str(job_id), "job.purpose": "password_reset"}
    assert root.status.status_code is StatusCode.UNSET
    assert len(spans) > 1


@pytest.mark.usefixtures("spans")
@pytest.mark.parametrize("outcome", ["retry", "failed"])
async def test_unsuccessful_jobs_are_marked(memory: InMemorySpanExporter, outcome: Any) -> None:
    letters, images, image_id = (
        InstrumentedDeliveryTelemetry(),
        InstrumentedImageTelemetry(),
        uuid.uuid7(),
    )

    with letters.job(uuid.uuid7(), EmailPurpose.EMAIL_CONFIRM):
        letters.attempt_finished(EmailPurpose.EMAIL_CONFIRM, outcome)
    with images.job(image_id):
        images.attempt_finished(outcome, "timeout")

    letter, image = _finished(memory)
    assert letter.status.status_code is StatusCode.ERROR
    assert image.status.status_code is StatusCode.ERROR
    assert image.name == "image.process"
    assert dict(image.attributes or {}) == {"job.id": str(image_id)}


@pytest.mark.usefixtures("spans")
async def test_log_fields_lead_to_the_trace(
    traced_app: FastAPI, memory: InMemorySpanExporter
) -> None:
    response, spans = await _request(traced_app, memory, "GET", "/probe/log")

    context = _server(spans).context
    assert context is not None
    assert response.json() == {
        "trace_id": trace.format_trace_id(context.trace_id),
        "span_id": trace.format_span_id(context.span_id),
    }


async def test_unknown_attributes_are_dropped_until_allowed() -> None:
    kept = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(AllowlistExporter(kept)))
    link = trace.Link(SpanContext(1, 2, is_remote=False), {"note": "SECRET"})
    attributes = {"http.url": "SECRET", "brand.new": "SECRET", "http.route": "/x"}

    with provider.get_tracer("t").start_as_current_span(
        "s", kind=SpanKind.CLIENT, attributes={**attributes, "net.peer.ip": "SECRET"}, links=[link]
    ) as span:
        span.add_event("note", {"message": "SECRET"})
        span.set_status(Status(StatusCode.ERROR, "SECRET"))
    provider.shutdown()

    [exported] = kept.get_finished_spans()
    assert json.loads(exported.to_json())["attributes"] == {"http.route": "/x"}
    assert exported.status.status_code is StatusCode.ERROR
    assert "SECRET" not in exported.to_json()
    assert [link.context.trace_id for link in exported.links] == [1]


async def test_only_requests_and_jobs_may_start_a_trace() -> None:
    sampler = RootSampler(1.0)

    decisions = {
        kind: sampler.should_sample(None, 1, "s", kind).decision
        for kind in (SpanKind.SERVER, SpanKind.INTERNAL, SpanKind.CLIENT)
    }

    assert decisions == {
        SpanKind.SERVER: Decision.RECORD_AND_SAMPLE,
        SpanKind.INTERNAL: Decision.RECORD_AND_SAMPLE,
        SpanKind.CLIENT: Decision.DROP,
    }
    assert RootSampler(0.0).should_sample(None, 1, "s", SpanKind.SERVER).decision is Decision.DROP


async def test_disabled_tracing_leaves_the_application_alone() -> None:
    app = FastAPI()

    instrument_requests(app, get_settings().tracing.model_copy(update={"enabled": False}))

    assert not getattr(app, "_is_instrumented_by_opentelemetry", False)
