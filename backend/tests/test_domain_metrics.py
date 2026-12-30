import asyncio
import inspect
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from metrics_probe import sample
from prometheus_client import REGISTRY
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.body_limit import BodyLimitMiddleware
from app.api.exceptions import register_exception_handlers
from app.api.idempotency import IdempotentReplayError, judge_repeat
from app.core.exceptions import AppError, IdempotencyInProgressError, QuotaExceededError
from app.core.idempotency import IdempotencyClaim, StoredIdempotencyDTO
from app.core.limits import RateLimit
from app.core.queues import QueueStateDTO
from app.core.rate_limit import RedisRateLimiter
from app.core.redis import close_redis, get_redis
from app.core.uow import SqlAlchemyUnitOfWorkBase
from app.modules.catalog.domain import limits as catalog_limits
from app.modules.catalog.infrastructure.instrumented_image_telemetry import (
    InstrumentedImageTelemetry,
)
from app.modules.catalog.infrastructure.structlog_audit_events import (
    StructlogAuditEvents as CatalogAuditEvents,
)
from app.modules.catalog.service.ports.image_telemetry import ImageTelemetry
from app.modules.identity.domain import limits as identity_limits
from app.modules.identity.domain.enums import EmailPurpose, LoginMethod
from app.modules.identity.infrastructure.instrumented_delivery_telemetry import (
    InstrumentedDeliveryTelemetry,
)
from app.modules.identity.infrastructure.structlog_audit_events import (
    StructlogAuditEvents as IdentityAuditEvents,
)
from app.modules.identity.infrastructure.structlog_security_events import StructlogSecurityEvents
from app.modules.identity.service.ports.delivery_telemetry import DeliveryTelemetry
from app.workers.common import measure_queue_until

LIMITS = {
    name: value
    for module in (identity_limits, catalog_limits)
    for name, value in vars(module).items()
    if isinstance(value, RateLimit)
}
ARGUMENTS: dict[Any, object] = {
    uuid.UUID: uuid.uuid7(),
    uuid.UUID | None: uuid.uuid7(),
    str: "probe",
    int: 1,
    Sequence[str]: ["title"],
    LoginMethod: LoginMethod.GOOGLE,
}
FINGERPRINT = b"f" * 32
NOW = datetime(2026, 12, 30, tzinfo=UTC)


type Labels = frozenset[tuple[str, str]]


def _all(name: str) -> dict[Labels, float]:
    return {
        frozenset(entry.labels.items()): entry.value
        for metric in REGISTRY.collect()
        for entry in metric.samples
        if entry.name == name
    }


def _grown(name: str, before: dict[Labels, float]) -> list[dict[str, str]]:
    return [
        dict(labels)
        for labels, value in _all(name).items()
        for _ in range(int(value - before.get(labels, 0)))
    ]


def _methods(adapter: type) -> list[str]:
    return [name for name in vars(adapter) if not name.startswith("_")]


def _call(adapter: object, name: str) -> None:
    method: Callable[..., None] = getattr(adapter, name)
    parameters = inspect.signature(method, eval_str=True).parameters.values()
    method(*(ARGUMENTS[parameter.annotation] for parameter in parameters))


@pytest.mark.parametrize("name", _methods(StructlogSecurityEvents))
def test_every_security_event_is_counted_once(name: str) -> None:
    before = _all("security_events_total")

    _call(StructlogSecurityEvents(), name)

    reasoned = {"login_failed", "google_login_rejected", "invite_rejected"}
    expected = {"event": name, "reason": "probe" if name in reasoned else ""}
    assert _grown("security_events_total", before) == [expected]


@pytest.mark.parametrize(
    ("adapter", "name"),
    [
        (adapter, name)
        for adapter in (IdentityAuditEvents, CatalogAuditEvents)
        for name in _methods(adapter)
    ],
)
def test_every_audit_event_is_counted_once(adapter: type, name: str) -> None:
    before = _all("audit_events_total")

    _call(adapter(), name)

    assert _grown("audit_events_total", before) == [{"event": name}]


def test_every_rate_limit_is_named_after_its_constant() -> None:
    assert len(LIMITS) == 21
    assert {f"{limit.name}_limit".upper() for limit in LIMITS.values()} == set(LIMITS)


@pytest.fixture
async def limiter(_point_redis_at_container: None) -> AsyncIterator[RedisRateLimiter]:
    get_redis.cache_clear()
    await get_redis().flushdb()

    yield RedisRateLimiter(get_redis(), 1.0)

    await close_redis()


@pytest.mark.parametrize("rule", LIMITS.values(), ids=LIMITS.keys())
async def test_only_a_refusal_by_a_rate_limit_is_counted(
    limiter: RedisRateLimiter, rule: RateLimit
) -> None:
    await get_redis().set("rate_limit:probe", rule.limit - 1, ex=60)
    before = _all("limit_rejections_total")

    allowed = await limiter.hit("probe", rule)
    after_allowed = _grown("limit_rejections_total", before)
    refused = await limiter.hit("probe", rule)

    assert allowed is None
    assert refused is not None
    assert after_allowed == []
    assert _grown("limit_rejections_total", before) == [{"kind": "rate", "name": rule.name}]


@pytest.fixture
async def small_client() -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    register_exception_handlers(app)
    app.add_middleware(BodyLimitMiddleware, max_body_bytes=10)

    @app.post("/quota")
    async def quota() -> None:
        raise QuotaExceededError("recipes", 500)

    @app.post("/conflict")
    async def conflict() -> None:
        raise AppError("broken")

    @app.post("/body")
    async def body(request: Request) -> int:
        return len(await request.body())

    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_quota_refusal_is_counted_by_its_name(small_client: httpx.AsyncClient) -> None:
    before = _all("limit_rejections_total")

    await small_client.post("/quota")
    await small_client.post("/conflict")

    assert _grown("limit_rejections_total", before) == [{"kind": "quota", "name": "recipes"}]


async def _chunks() -> AsyncIterator[bytes]:
    for _ in range(3):
        yield b"x" * 5


async def test_too_large_body_is_counted_declared_or_streamed(
    small_client: httpx.AsyncClient,
) -> None:
    before = _all("limit_rejections_total")

    statuses = [
        (await small_client.post("/body", content=b"x" * 10)).status_code,
        (await small_client.post("/body", headers={"Content-Length": "ten"})).status_code,
        (await small_client.post("/body", content=b"x" * 11)).status_code,
        (await small_client.post("/body", content=_chunks())).status_code,
    ]

    assert statuses == [200, 400, 413, 413]
    assert _grown("limit_rejections_total", before) == [{"kind": "size", "name": "body"}] * 2


def _stored(**changes: Any) -> StoredIdempotencyDTO:
    values: dict[str, Any] = {
        "fingerprint": FINGERPRINT,
        "created_at": NOW,
        "response_status": 201,
        "response_headers": {},
        "response_body": b"{}",
    }
    return StoredIdempotencyDTO(**(values | changes))


@pytest.mark.parametrize(
    ("stored", "outcome"),
    [
        (_stored(), "replayed"),
        (_stored(fingerprint=b"o" * 32), "key_reused"),
        (_stored(response_status=None), "in_progress"),
        (
            _stored(response_status=None, created_at=NOW - timedelta(days=1)),
            "already_applied",
        ),
        (_stored(response_body=None), "already_applied"),
    ],
)
def test_repeat_is_counted_by_its_outcome(stored: StoredIdempotencyDTO, outcome: str) -> None:
    before = _all("idempotency_outcomes_total")

    with pytest.raises((IdempotentReplayError, AppError)):
        judge_repeat(stored, FINGERPRINT, NOW)

    assert _grown("idempotency_outcomes_total", before) == [{"outcome": outcome}]


class SilentSession:
    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...

    async def close(self) -> None: ...


class BareUnitOfWork(SqlAlchemyUnitOfWorkBase):
    def _bind(self, session: AsyncSession) -> None: ...


async def _commit_twice(monkeypatch: pytest.MonkeyPatch, won: bool, with_key: bool = True) -> None:
    async def claim(session: AsyncSession, claimed: IdempotencyClaim) -> bool:
        return won

    monkeypatch.setattr("app.core.uow.claim", claim)
    key = IdempotencyClaim(user_id=uuid.uuid7(), key="k", fingerprint=FINGERPRINT)
    uow = BareUnitOfWork(
        cast("async_sessionmaker[AsyncSession]", SilentSession), key if with_key else None
    )
    async with uow:
        await uow.commit()
        await uow.commit()


async def test_first_request_with_a_key_is_counted_once(monkeypatch: pytest.MonkeyPatch) -> None:
    before = _all("idempotency_outcomes_total")

    await _commit_twice(monkeypatch, won=True)
    await _commit_twice(monkeypatch, won=True, with_key=False)

    assert _grown("idempotency_outcomes_total", before) == [{"outcome": "claimed"}]


async def test_lost_race_for_a_key_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    before = _all("idempotency_outcomes_total")

    with pytest.raises(IdempotencyInProgressError):
        await _commit_twice(monkeypatch, won=False)

    assert _grown("idempotency_outcomes_total", before) == [{"outcome": "in_progress"}]


def test_letter_attempt_is_counted_by_purpose_and_outcome() -> None:
    telemetry: DeliveryTelemetry = InstrumentedDeliveryTelemetry()
    before = _all("mail_jobs_total")

    telemetry.attempt_finished(EmailPurpose.PASSWORD_RESET, "retry")

    assert _grown("mail_jobs_total", before) == [{"purpose": "password_reset", "outcome": "retry"}]


def test_image_attempt_is_counted_and_timed() -> None:
    telemetry: ImageTelemetry = InstrumentedImageTelemetry()
    before, seconds = _all("image_jobs_total"), sample("image_processing_seconds_sum")

    telemetry.attempt_finished("ready")
    telemetry.attempt_finished("failed", "decode_error")
    telemetry.attempt_took(1.5)

    assert _grown("image_jobs_total", before) == [
        {"outcome": "ready", "reason": ""},
        {"outcome": "failed", "reason": "decode_error"},
    ]
    assert sample("image_processing_seconds_sum") - seconds == pytest.approx(1.5)


async def test_queue_is_measured_again_after_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.workers.common.QUEUE_MEASURE_INTERVAL_SECONDS", 0.01)
    stop = asyncio.Event()
    answers: list[QueueStateDTO | None] = [QueueStateDTO(9, 9.0), None, QueueStateDTO(4, 61.5)]

    async def measure() -> QueueStateDTO:
        answer = answers.pop(0)
        if not answers:
            stop.set()
        if answer is None:
            raise ConnectionError("database is gone")
        return answer

    async with asyncio.timeout(5):
        await measure_queue_until(stop, "probe", measure)

    assert sample("queue_pending", queue="probe") == 4
    assert sample("queue_oldest_seconds", queue="probe") == 61.5
