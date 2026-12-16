from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import get_session_factory
from app.modules.catalog.infrastructure.uow import SqlAlchemyCatalogUnitOfWork
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork


def get_uow(
    session_factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> UnitOfWork:
    return SqlAlchemyCatalogUnitOfWork(session_factory)
