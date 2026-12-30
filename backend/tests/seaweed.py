import asyncio
import json
import time
from collections.abc import Generator
from contextlib import AbstractAsyncContextManager, contextmanager
from typing import TYPE_CHECKING

from pydantic import SecretStr
from testcontainers.core.container import DockerContainer

from app.core.config import StorageSection
from app.core.storage import open_storage_client

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

IMAGE = "chrislusf/seaweedfs:4.59"
BUCKET = "recipes"
ACCESS_KEY = "test-access"
SECRET_KEY = "test-secret"
WORKER_ACCESS_KEY = "test-worker-access"
WORKER_SECRET_KEY = "test-worker-secret"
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
        },
        {
            "name": "worker",
            "credentials": [{"accessKey": WORKER_ACCESS_KEY, "secretKey": WORKER_SECRET_KEY}],
            "actions": [
                f"Read:{BUCKET}/uploads/*",
                f"Write:{BUCKET}/uploads/*",
                f"Read:{BUCKET}/images/*",
                f"Write:{BUCKET}/images/*",
                f"List:{BUCKET}",
            ],
        },
    ]
}


def open_api_client(endpoint_url: str, **overrides: float) -> AbstractAsyncContextManager[S3Client]:
    settings = StorageSection.model_validate(overrides)
    return open_storage_client(settings, endpoint_url, ACCESS_KEY, SecretStr(SECRET_KEY))


def open_worker_client(endpoint_url: str) -> AbstractAsyncContextManager[S3Client]:
    return open_storage_client(
        StorageSection(), endpoint_url, WORKER_ACCESS_KEY, SecretStr(WORKER_SECRET_KEY)
    )


async def _wait_until_writable(endpoint_url: str) -> None:
    deadline = time.monotonic() + READY_SECONDS
    async with open_api_client(endpoint_url) as client:
        while True:
            try:
                await client.put_object(Bucket=BUCKET, Key="uploads/ready", Body=b"x")
            except Exception:
                if time.monotonic() > deadline:
                    raise
                await asyncio.sleep(0.3)
            else:
                return


@contextmanager
def running_storage() -> Generator[str]:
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
