from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.idempotency import remember_claim
from app.core.config import Settings, get_settings
from app.core.db import get_session_factory
from app.core.idempotency import IdempotencyClaim
from app.core.rate_limit import RedisRateLimiter
from app.core.redis import get_redis
from app.modules.catalog.infrastructure.s3_object_storage import S3ObjectStorage
from app.modules.catalog.infrastructure.s3_url_signer import S3ImageUrls
from app.modules.catalog.infrastructure.structlog_audit_events import StructlogAuditEvents
from app.modules.catalog.infrastructure.uow import SqlAlchemyCatalogUnitOfWork
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.image_urls import ImageUrls
from app.modules.catalog.service.ports.object_storage import ObjectStorage
from app.modules.catalog.service.ports.rate_limiter import RateLimiter
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.routes.dependencies import idempotency_claim


def get_uow(
    session_factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> UnitOfWork:
    return SqlAlchemyCatalogUnitOfWork(session_factory)


def get_idempotent_uow(
    request: Request,
    session_factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
    claim: Annotated[IdempotencyClaim | None, Depends(idempotency_claim)],
) -> UnitOfWork:
    if claim is None:
        return SqlAlchemyCatalogUnitOfWork(session_factory)
    return SqlAlchemyCatalogUnitOfWork(
        session_factory, idempotency=claim, on_claimed=remember_claim(request, claim)
    )


def get_audit_events() -> AuditEvents:
    return StructlogAuditEvents()


def get_rate_limiter(
    client: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RateLimiter:
    return RedisRateLimiter(
        client=client, operation_timeout_seconds=settings.rate_limit.operation_timeout_seconds
    )


def get_object_storage(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> ObjectStorage:
    return S3ObjectStorage(
        client=request.app.state.storage_client,
        signing_client=request.app.state.storage_signing_client,
        bucket=settings.storage.bucket,
    )


def get_image_urls(settings: Annotated[Settings, Depends(get_settings)]) -> ImageUrls:
    access_key, secret_key = settings.storage.require_api_credentials()
    return S3ImageUrls(
        origin=settings.storage.public_endpoint_url,
        region=settings.storage.region,
        bucket=settings.storage.bucket,
        access_key=access_key,
        secret_key=secret_key,
        now=lambda: datetime.now(UTC),
    )
