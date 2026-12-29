import asyncio
import json
import socket
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)
from fastapi import FastAPI
from pydantic import SecretStr
from testcontainers.core.container import DockerContainer

from app.core.config import StorageSection, get_settings
from app.core.storage import open_storage_client
from app.main import lifespan

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

IMAGE = "chrislusf/seaweedfs:4.59"
BUCKET = "recipes"
ACCESS_KEY = "test-access"
SECRET_KEY = "test-secret"
KEY = "uploads/test/x"
SIZE = 1024
READY_SECONDS = 45

IDENTITIES = {
    "identities": [
        {
            "name": "api",
            "credentials": [{"accessKey": ACCESS_KEY, "secretKey": SECRET_KEY}],
            "actions": [
                f"Read:{BUCKET}/uploads/*",
                f"Write:{BUCKET}/uploads/*",
                f"Read:{BUCKET}/images/*",
                f"List:{BUCKET}",
            ],
        }
    ]
}


def _open(endpoint_url: str, **overrides: float) -> AbstractAsyncContextManager[S3Client]:
    settings = StorageSection.model_validate(overrides)
    return open_storage_client(settings, endpoint_url, ACCESS_KEY, SecretStr(SECRET_KEY))


async def _wait_until_writable(endpoint_url: str) -> None:
    deadline = time.monotonic() + READY_SECONDS
    async with _open(endpoint_url) as client:
        while True:
            try:
                await client.put_object(Bucket=BUCKET, Key="uploads/ready", Body=b"x")
            except Exception:
                if time.monotonic() > deadline:
                    raise
                await asyncio.sleep(0.3)
            else:
                return


@pytest.fixture(scope="module")
def storage_url() -> Iterator[str]:
    container = (
        DockerContainer(IMAGE)
        .with_exposed_ports(8333)
        .with_copy_into_container(json.dumps(IDENTITIES).encode(), "/etc/s3.json")
        .with_command(
            f"mini -dir=/data -ip.bind=0.0.0.0 -bucket={BUCKET} -s3.config=/etc/s3.json "
            "-webdav=false -mq.broker=false -admin.ui=false -s3.port.iceberg=0 -s3.port.lance=0"
        )
    )
    with container:
        url = f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8333)}"
        asyncio.run(_wait_until_writable(url))
        yield url


@pytest.fixture
async def client(storage_url: str) -> AsyncIterator[S3Client]:
    async with _open(storage_url) as opened:
        yield opened


async def _upload_url(client: S3Client) -> str:
    return await client.generate_presigned_url(
        "put_object",
        Params={"Bucket": BUCKET, "Key": KEY, "ContentLength": SIZE},
        ExpiresIn=600,
    )


async def _put(url: str, size: int) -> int:
    async with httpx.AsyncClient() as http:
        return (await http.put(url, content=b"x" * size)).status_code


async def test_signed_upload_covers_the_size() -> None:
    async with _open("http://localhost:8333") as client:
        query = parse_qs(urlsplit(await _upload_url(client)).query)

    assert query["X-Amz-SignedHeaders"] == ["content-length;host"]
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]


async def test_signed_url_points_at_the_given_address() -> None:
    async with _open("https://files.recipes.ru") as client:
        url = urlsplit(await _upload_url(client))

    assert (url.scheme, url.netloc, url.path) == ("https", "files.recipes.ru", f"/{BUCKET}/{KEY}")


async def test_upload_of_the_signed_size_is_accepted(client: S3Client) -> None:
    assert await _put(await _upload_url(client), SIZE) == 200
    assert (await client.head_object(Bucket=BUCKET, Key=KEY))["ContentLength"] == SIZE


@pytest.mark.parametrize("size", [SIZE - 1, SIZE + 1])
async def test_upload_of_another_size_is_rejected(client: S3Client, size: int) -> None:
    assert await _put(await _upload_url(client), size) == 403


async def test_upload_to_another_key_is_rejected(client: S3Client) -> None:
    url = (await _upload_url(client)).replace(KEY, "uploads/test/y")

    assert await _put(url, SIZE) == 403


async def test_missing_object_is_told_apart_from_denied_access(client: S3Client) -> None:
    with pytest.raises(ClientError) as missing:
        await client.head_object(Bucket=BUCKET, Key="uploads/test/none")
    with pytest.raises(ClientError) as denied:
        await client.put_object(Bucket=BUCKET, Key="images/test/x", Body=b"x")

    assert missing.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404
    assert denied.value.response["ResponseMetadata"]["HTTPStatusCode"] == 403


async def test_silent_storage_is_abandoned_without_blocking_others() -> None:
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.02)
            ticks += 1

    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"http://127.0.0.1:{silent.getsockname()[1]}"
        async with _open(url, connect_timeout_seconds=0.2, read_timeout_seconds=0.2) as client:
            ticking = asyncio.create_task(tick())
            started = time.monotonic()
            with pytest.raises((ReadTimeoutError, ConnectTimeoutError)):
                await client.head_object(Bucket=BUCKET, Key=KEY)
            elapsed = time.monotonic() - started
            ticking.cancel()

    assert 0.4 <= elapsed < 3
    assert ticks >= 10


async def test_stopped_storage_is_reported() -> None:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]

    async with _open(f"http://127.0.0.1:{port}") as client:
        with pytest.raises(EndpointConnectionError):
            await client.head_object(Bucket=BUCKET, Key=KEY)


@pytest.fixture
def _quiet_start(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr("app.main.configure_logging", lambda: None)
    for name in ("DB__USER", "DB__PASSWORD", "DB__NAME", "REDIS__PASSWORD", "SECURITY__SECRET_KEY"):
        monkeypatch.setenv(name, "unused")
    get_settings.cache_clear()

    yield

    get_settings.cache_clear()


@pytest.mark.usefixtures("_quiet_start")
async def test_application_prepares_clients_for_both_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STORAGE__ENDPOINT_URL", "http://storage:8333")
    monkeypatch.setenv("STORAGE__PUBLIC_ENDPOINT_URL", "https://files.recipes.ru")
    app = FastAPI()

    async with lifespan(app):
        assert app.state.storage_client.meta.endpoint_url == "http://storage:8333"
        assert app.state.storage_signing_client.meta.endpoint_url == "https://files.recipes.ru"


@pytest.mark.usefixtures("_quiet_start")
async def test_application_does_not_start_without_its_storage_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = get_settings().storage.model_copy(update={"api_secret_key": None})
    settings = get_settings().model_copy(update={"storage": storage})
    monkeypatch.setattr("app.main.get_settings", lambda: settings)

    with pytest.raises(ValueError, match="STORAGE__API_SECRET_KEY"):
        async with lifespan(FastAPI()):
            pass


@pytest.mark.usefixtures("_quiet_start")
async def test_application_closes_both_clients_on_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    closed: list[str] = []

    @asynccontextmanager
    async def recorded(
        settings: StorageSection, endpoint_url: str, access_key: str, secret_key: SecretStr
    ) -> AsyncIterator[object]:
        opened.append(endpoint_url)
        yield object()
        closed.append(endpoint_url)

    monkeypatch.setattr("app.main.open_storage_client", recorded)

    async with lifespan(FastAPI()):
        assert len(opened) == 2
        assert closed == []

    assert sorted(closed) == sorted(opened)
