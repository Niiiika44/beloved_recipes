from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.idempotency import remember_claim
from app.core.db import get_session_factory
from app.core.idempotency import IdempotencyClaim
from app.modules.catalog.infrastructure.structlog_audit_events import StructlogAuditEvents
from app.modules.catalog.infrastructure.uow import SqlAlchemyCatalogUnitOfWork
from app.modules.catalog.service.ports.audit_events import AuditEvents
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
