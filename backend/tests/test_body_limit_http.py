from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI, Request, Response

from app.api.body_limit import MAX_BODY_BYTES

SPY = "/api/v1/_spy"
PROBLEM_JSON = "application/problem+json"
CHUNK = 65_536


@pytest.fixture
def received(app: FastAPI) -> list[int]:
    lengths: list[int] = []

    async def spy(request: Request) -> Response:
        lengths.append(len(await request.body()))
        return Response(status_code=200)

    app.add_api_route(SPY, spy, methods=["POST"])
    return lengths


async def _stream(total: int) -> AsyncIterator[bytes]:
    sent = 0
    while sent < total:
        size = min(CHUNK, total - sent)
        sent += size
        yield b"x" * size


async def test_body_over_the_limit_is_refused_before_the_endpoint(
    client: httpx.AsyncClient, received: list[int]
) -> None:
    response = await client.post(
        SPY, content=b"x" * (MAX_BODY_BYTES + 1), headers={"X-Request-ID": "big-body-1"}
    )

    assert response.status_code == 413
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.headers["x-request-id"] == "big-body-1"
    body = response.json()
    assert (body["type"], body["title"], body["instance"]) == (
        "about:blank",
        "Content Too Large",
        SPY,
    )
    assert body["request_id"] == "big-body-1"
    assert received == []


async def test_body_of_exactly_the_limit_reaches_the_endpoint(
    client: httpx.AsyncClient, received: list[int]
) -> None:
    response = await client.post(SPY, content=b"x" * MAX_BODY_BYTES)

    assert response.status_code == 200
    assert received == [MAX_BODY_BYTES]


async def test_declared_length_over_the_limit_is_refused_without_reading(
    client: httpx.AsyncClient, received: list[int]
) -> None:
    request = client.build_request("POST", SPY, content=b"{}")
    request.headers["content-length"] = str(MAX_BODY_BYTES + 1)

    response = await client.send(request)

    assert response.status_code == 413
    assert received == []


async def test_streamed_body_over_the_limit_is_refused(
    client: httpx.AsyncClient, received: list[int]
) -> None:
    response = await client.post(SPY, content=_stream(MAX_BODY_BYTES + 1))

    assert response.status_code == 413
    assert response.headers["content-type"] == PROBLEM_JSON
    assert received == []


async def test_streamed_body_of_exactly_the_limit_reaches_the_endpoint(
    client: httpx.AsyncClient, received: list[int]
) -> None:
    response = await client.post(SPY, content=_stream(MAX_BODY_BYTES))

    assert response.status_code == 200
    assert received == [MAX_BODY_BYTES]


@pytest.mark.parametrize("declared", ["abc", "-1", "1e3", ""])
async def test_malformed_content_length_is_400(
    client: httpx.AsyncClient, received: list[int], declared: str
) -> None:
    request = client.build_request("POST", SPY, content=b"{}")
    request.headers["content-length"] = declared

    response = await client.send(request)

    assert response.status_code == 400
    assert response.headers["content-type"] == PROBLEM_JSON
    assert received == []


async def test_real_endpoint_refuses_an_oversized_json_body(client: httpx.AsyncClient) -> None:
    padding = "x" * MAX_BODY_BYTES
    response = await client.post(
        "/api/v1/auth/login", json={"email": "cook@example.com", "password": padding}
    )

    assert response.status_code == 413


async def test_streamed_oversized_body_to_a_json_endpoint_is_413(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/login",
        content=_stream(MAX_BODY_BYTES + 1),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 413
    assert response.json()["title"] == "Content Too Large"


def test_limit_is_one_mebibyte() -> None:
    assert MAX_BODY_BYTES == 1_048_576
