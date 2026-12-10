import httpx
import pytest
from fastapi import FastAPI, Response

from app.api.body_limit import MAX_BODY_BYTES
from app.api.security_headers import SECURITY_HEADERS

OWN = "/api/v1/_own_headers"


@pytest.fixture
def own_headers(app: FastAPI) -> None:
    async def own() -> Response:
        return Response(
            status_code=200,
            headers={"Cache-Control": "private, max-age=60", "X-Frame-Options": "SAMEORIGIN"},
        )

    app.add_api_route(OWN, own, methods=["GET"])


def _security(response: httpx.Response) -> dict[str, str | None]:
    return {name: response.headers.get(name) for name in SECURITY_HEADERS}


@pytest.mark.parametrize(
    ("method", "path", "body", "status"),
    [
        ("GET", "/healthz", None, 200),
        ("GET", "/api/v1/users/me", None, 401),
        ("GET", "/api/v1/no-such-thing", None, 404),
        ("POST", "/api/v1/auth/login", b"x" * (MAX_BODY_BYTES + 1), 413),
    ],
    ids=["health", "unauthorized", "not-found", "too-large"],
)
async def test_every_response_carries_the_security_headers(
    client: httpx.AsyncClient, method: str, path: str, body: bytes | None, status: int
) -> None:
    response = await client.request(method, path, content=body)

    assert response.status_code == status
    assert _security(response) == SECURITY_HEADERS


def test_security_header_values() -> None:
    assert SECURITY_HEADERS == {
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
        "Cross-Origin-Resource-Policy": "same-origin",
    }


@pytest.mark.parametrize("path", ["/api/v1/users/me", "/api/v1/no-such-thing"])
async def test_api_responses_are_not_stored_by_default(
    client: httpx.AsyncClient, path: str
) -> None:
    response = await client.get(path)

    assert response.headers["cache-control"] == "no-store"


async def test_too_large_api_response_is_not_stored(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/auth/login", content=b"x" * (MAX_BODY_BYTES + 1))

    assert response.headers["cache-control"] == "no-store"


async def test_responses_outside_the_api_are_not_forced_to_no_store(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/healthz")

    assert response.headers.get("cache-control") != "no-store"


@pytest.mark.usefixtures("own_headers")
async def test_endpoint_keeps_its_own_cache_and_frame_policy(client: httpx.AsyncClient) -> None:
    response = await client.get(OWN)

    assert response.headers["cache-control"] == "private, max-age=60"
    assert response.headers["x-frame-options"] == "SAMEORIGIN"
    assert response.headers["x-content-type-options"] == "nosniff"
