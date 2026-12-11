from typing import cast

import structlog
from fastapi import Request
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response, StreamingResponse

from app.api.idempotency import CLAIM_STATE, WITHHOLD_STATE
from app.core.db import get_session_factory
from app.core.idempotency import IDEMPOTENCY_MAX_STORED_BODY, REPLAYED_HEADERS
from app.core.idempotency_store import save_response

logger = structlog.get_logger(__name__)


async def save_idempotent_response(
    request: Request, call_next: RequestResponseEndpoint
) -> Response:
    response = await call_next(request)
    claim = getattr(request.state, CLAIM_STATE, None)
    if claim is None:
        return response
    streamed = cast(StreamingResponse, response)
    chunks = [chunk async for chunk in streamed.body_iterator]
    body = b"".join(chunk.encode() if isinstance(chunk, str) else bytes(chunk) for chunk in chunks)
    withheld = getattr(request.state, WITHHOLD_STATE, False)
    kept = None if withheld or len(body) > IDEMPOTENCY_MAX_STORED_BODY else body
    replayed = {
        name: response.headers[name] for name in REPLAYED_HEADERS if name in response.headers
    }
    try:
        async with get_session_factory()() as session:
            await save_response(session, claim, response.status_code, replayed, kept)
            await session.commit()
    except Exception:
        logger.warning("idempotency.response_not_saved", exc_info=True)
    return Response(content=body, status_code=response.status_code, headers=response.headers)
