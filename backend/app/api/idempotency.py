from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, NoReturn
from uuid import UUID

from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import get_session_factory
from app.core.exceptions import (
    IdempotencyInProgressError,
    IdempotencyKeyInvalidError,
    IdempotencyKeyReusedError,
    RequestAlreadyAppliedError,
)
from app.core.idempotency import (
    IDEMPOTENCY_KEY_PATTERN,
    IDEMPOTENCY_RESPONSE_GRACE,
    IdempotencyClaim,
    StoredIdempotencyDTO,
    request_fingerprint,
)
from app.core.idempotency_store import find
from app.core.metrics import IDEMPOTENCY_OUTCOMES

IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"
REPLAYED_MARK_HEADER = "Idempotent-Replayed"
CLAIM_STATE = "idempotency_claim"
WITHHOLD_STATE = "idempotency_withhold_body"


IDEMPOTENCY_RESPONSES: dict[int, str] = {
    409: "an earlier request with this Idempotency-Key is still in progress, see Retry-After "
    "(idempotency-key-in-progress), or was applied and its response is not kept "
    "(request-already-applied)",
    422: "Idempotency-Key is malformed (idempotency-key-invalid) or was used for a different "
    "request (idempotency-key-reused)",
}


def with_idempotency(responses: dict[int | str, dict[str, Any]]) -> dict[int | str, dict[str, Any]]:
    merged = dict(responses)
    for code, text in IDEMPOTENCY_RESPONSES.items():
        current = merged.get(code, {}).get("description")
        description = f"{current}; or {text}" if current else text[0].upper() + text[1:]
        merged[code] = {"description": description}
    return merged


def remember_claim(request: Request, claim: IdempotencyClaim) -> Callable[[], None]:
    def remember() -> None:
        setattr(request.state, CLAIM_STATE, claim)

    return remember


def withhold_response_body(request: Request) -> None:
    setattr(request.state, WITHHOLD_STATE, True)


class IdempotentReplayError(Exception):
    def __init__(self, status: int, headers: Mapping[str, str], body: bytes) -> None:
        super().__init__(status)
        self.status = status
        self.headers = dict(headers)
        self.body = body


def judge_repeat(stored: StoredIdempotencyDTO, fingerprint: bytes, now: datetime) -> NoReturn:
    if stored.fingerprint != fingerprint:
        IDEMPOTENCY_OUTCOMES.labels("key_reused").inc()
        raise IdempotencyKeyReusedError("This Idempotency-Key was used for a different request")
    if stored.response_status is None:
        if now - stored.created_at < IDEMPOTENCY_RESPONSE_GRACE:
            IDEMPOTENCY_OUTCOMES.labels("in_progress").inc()
            raise IdempotencyInProgressError(
                "A request with this Idempotency-Key is still in progress", retry_after_seconds=1
            )
        IDEMPOTENCY_OUTCOMES.labels("already_applied").inc()
        raise RequestAlreadyAppliedError("The request was applied, but its response was lost")
    if stored.response_body is None:
        IDEMPOTENCY_OUTCOMES.labels("already_applied").inc()
        raise RequestAlreadyAppliedError("The request was applied; its response is not kept")
    IDEMPOTENCY_OUTCOMES.labels("replayed").inc()
    raise IdempotentReplayError(
        stored.response_status, stored.response_headers or {}, stored.response_body
    )


def make_idempotency_dependency(
    current_user_id: Callable[..., Awaitable[UUID]],
) -> Callable[..., Awaitable[IdempotencyClaim | None]]:
    async def idempotency_claim(
        request: Request,
        user_id: Annotated[UUID, Depends(current_user_id)],
        session_factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
        key: Annotated[
            str | None,
            Header(
                alias=IDEMPOTENCY_KEY_HEADER,
                description="Optional key that makes a retry of this request safe; 1-255 "
                "printable ASCII characters, unique per user action",
            ),
        ] = None,
    ) -> IdempotencyClaim | None:
        if key is None:
            return None
        if IDEMPOTENCY_KEY_PATTERN.fullmatch(key) is None:
            raise IdempotencyKeyInvalidError(
                "Idempotency-Key must be 1 to 255 printable ASCII characters without spaces"
            )
        fingerprint = request_fingerprint(request.method, request.url.path, await request.body())
        async with session_factory() as session:
            stored = await find(session, user_id, key)
        if stored is not None:
            judge_repeat(stored, fingerprint, datetime.now(UTC))
        return IdempotencyClaim(user_id=user_id, key=key, fingerprint=fingerprint)

    return idempotency_claim
