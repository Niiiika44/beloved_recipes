from collections.abc import Callable, Sequence

from fastapi import FastAPI
from opentelemetry import propagate, trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.propagators import textmap
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import (
    Decision,
    ParentBased,
    Sampler,
    SamplingResult,
    TraceIdRatioBased,
)
from opentelemetry.trace import Link, SpanKind, Status, TraceState
from opentelemetry.util.types import Attributes, AttributeValue
from sqlalchemy.ext.asyncio import AsyncEngine
from structlog.typing import EventDict, WrappedLogger

from app.core.config import TracingSection

EXPORT_TIMEOUT_SECONDS = 2
PROBES = r"^[^/]+//[^/]+/(healthz|readyz)$"

ALLOWED_ATTRIBUTES = frozenset(
    {
        "http.method",
        "http.route",
        "http.status_code",
        "db.system",
        "db.operation",
        "db.statement",
        "db.redis.pipeline_length",
        "request.id",
        "job.id",
        "job.purpose",
    }
)
CLIENT_IP = "net.peer.ip"
EXCEPTION_TYPE = "exception.type"


class AllowlistExporter(SpanExporter):
    def __init__(self, inner: SpanExporter):
        self._inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._inner.export([_clean(span) for span in spans])

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._inner.force_flush(timeout_millis)


def _only(attributes: Attributes, allowed: frozenset[str]) -> dict[str, AttributeValue]:
    return {name: value for name, value in (attributes or {}).items() if name in allowed}


def _clean(span: ReadableSpan) -> ReadableSpan:
    allowed = ALLOWED_ATTRIBUTES
    if span.kind is SpanKind.SERVER:
        allowed |= {CLIENT_IP}
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=_only(span.attributes, allowed),
        events=[
            Event(event.name, _only(event.attributes, frozenset({EXCEPTION_TYPE})), event.timestamp)
            for event in span.events
        ],
        links=[Link(link.context) for link in span.links],
        kind=span.kind,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class RootSampler(Sampler):
    def __init__(self, ratio: float):
        self._by_ratio = TraceIdRatioBased(ratio)

    def should_sample(
        self,
        parent_context: Context | None,
        trace_id: int,
        name: str,
        kind: SpanKind | None = None,
        attributes: Attributes = None,
        links: Sequence[Link] | None = None,
        trace_state: TraceState | None = None,
    ) -> SamplingResult:
        if kind is SpanKind.CLIENT:
            return SamplingResult(Decision.DROP)
        return self._by_ratio.should_sample(
            parent_context, trace_id, name, kind, attributes, links, trace_state
        )

    def get_description(self) -> str:
        return f"RootSampler{{{self._by_ratio.get_description()}}}"


class ClosedPropagator(textmap.TextMapPropagator):
    def extract(
        self,
        carrier: textmap.CarrierT,
        context: Context | None = None,
        getter: textmap.Getter[textmap.CarrierT] = textmap.default_getter,
    ) -> Context:
        return Context() if context is None else context

    def inject(
        self,
        carrier: textmap.CarrierT,
        context: Context | None = None,
        setter: textmap.Setter[textmap.CarrierT] = textmap.default_setter,
    ) -> None:
        return None

    @property
    def fields(self) -> set[str]:
        return set()


def instrument_requests(app: FastAPI, settings: TracingSection) -> None:
    if settings.enabled:
        FastAPIInstrumentor.instrument_app(
            app, excluded_urls=PROBES, exclude_spans=["receive", "send"]
        )


def start_tracing(
    settings: TracingSection, service: str, engine: AsyncEngine
) -> Callable[[], None]:
    if not settings.enabled:
        return _nothing_to_stop
    provider = TracerProvider(
        sampler=ParentBased(RootSampler(settings.sample_ratio)),
        resource=Resource.create({SERVICE_NAME: service}),
    )
    exporter = OTLPSpanExporter(endpoint=settings.endpoint, timeout=EXPORT_TIMEOUT_SECONDS)
    provider.add_span_processor(BatchSpanProcessor(AllowlistExporter(exporter)))
    propagate.set_global_textmap(ClosedPropagator())
    trace.set_tracer_provider(provider)
    sql, redis, http = SQLAlchemyInstrumentor(), RedisInstrumentor(), HTTPXClientInstrumentor()
    sql.instrument(engine=engine.sync_engine)
    redis.instrument()
    http.instrument()

    def stop() -> None:
        for instrumentor in (sql, redis, http):
            instrumentor.uninstrument()
        provider.shutdown()

    return stop


def _nothing_to_stop() -> None:
    return None


def mark_request(request_id: str) -> None:
    trace.get_current_span().set_attribute("request.id", request_id)


def add_trace_ids(logger: WrappedLogger, method_name: str, event_dict: EventDict) -> EventDict:
    context = trace.get_current_span().get_span_context()
    if context.is_valid and context.trace_flags.sampled:
        event_dict["trace_id"] = trace.format_trace_id(context.trace_id)
        event_dict["span_id"] = trace.format_span_id(context.span_id)
    return event_dict
