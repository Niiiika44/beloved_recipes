import http

from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.exceptions import problem_response_for_path
from app.core.metrics import LIMIT_REJECTIONS

MAX_BODY_BYTES = 1_048_576


def _declared_length(scope: Scope) -> str | None:
    for name, value in scope["headers"]:
        if name == b"content-length":
            return bytes(value).decode("latin-1").strip()
    return None


async def _refuse(scope: Scope, receive: Receive, send: Send, status: int) -> None:
    if status == http.HTTPStatus.CONTENT_TOO_LARGE:
        LIMIT_REJECTIONS.labels("size", "body").inc()
    response = problem_response_for_path(
        scope["path"], status=status, title=http.HTTPStatus(status).phrase
    )
    await response(scope, receive, send)


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_body_bytes: int = MAX_BODY_BYTES) -> None:
        self._app = app
        self._max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        declared = _declared_length(scope)
        if declared is not None and not declared.isdigit():
            await _refuse(scope, receive, send, http.HTTPStatus.BAD_REQUEST)
            return
        if declared is not None and int(declared) > self._max_body_bytes:
            await _refuse(scope, receive, send, http.HTTPStatus.CONTENT_TOO_LARGE)
            return

        received = 0
        exceeded = False
        started = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self._max_body_bytes:
                    exceeded = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if exceeded:
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self._app(scope, limited_receive, guarded_send)
        except ClientDisconnect:
            if not exceeded:
                raise
        if exceeded and not started:
            await _refuse(scope, receive, send, http.HTTPStatus.CONTENT_TOO_LARGE)
