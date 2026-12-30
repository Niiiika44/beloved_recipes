from abc import ABC, abstractmethod
from collections.abc import Callable
from types import TracebackType
from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import IdempotencyInProgressError
from app.core.idempotency import IdempotencyClaim
from app.core.idempotency_store import claim
from app.core.metrics import IDEMPOTENCY_OUTCOMES


class SqlAlchemyUnitOfWorkBase(ABC):
    _session: AsyncSession
    _committed: bool

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        idempotency: IdempotencyClaim | None = None,
        on_claimed: Callable[[], None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._idempotency = idempotency
        self._on_claimed = on_claimed
        self._claimed = False

    @abstractmethod
    def _bind(self, session: AsyncSession) -> None: ...

    async def __aenter__(self) -> Self:
        self._session = self._session_factory()
        self._committed = False
        self._bind(self._session)
        return self

    async def commit(self) -> None:
        pending = None if self._claimed else self._idempotency
        if pending is not None and not await claim(self._session, pending):
            IDEMPOTENCY_OUTCOMES.labels("in_progress").inc()
            raise IdempotencyInProgressError(
                "A request with this Idempotency-Key is still in progress", retry_after_seconds=1
            )
        await self._session.commit()
        self._committed = True
        if pending is not None:
            self._claimed = True
            IDEMPOTENCY_OUTCOMES.labels("claimed").inc()
            if self._on_claimed is not None:
                self._on_claimed()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        try:
            if not self._committed:
                await self._session.rollback()
        finally:
            await self._session.close()
