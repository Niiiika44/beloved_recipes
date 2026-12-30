import asyncio
import os
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pydantic import SecretStr
from seaweed import ACCESS_KEY, BUCKET, open_api_client, open_worker_client

from app.core.config import StorageSection
from app.core.exceptions import DependencyUnavailableError
from app.core.storage import open_storage_client
from app.modules.catalog.infrastructure.s3_object_storage import S3ObjectStorage

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client


async def test_size_of_a_file_is_told_and_a_missing_one_is_none(storage_url: str) -> None:
    async with open_api_client(storage_url) as client:
        storage = S3ObjectStorage(client, client, BUCKET)
        await client.put_object(Bucket=BUCKET, Key="uploads/size/x", Body=b"x" * 7)

        assert await storage.size_of("uploads/size/x") == 7
        assert await storage.size_of("uploads/size/none") is None


async def test_denied_access_is_a_failure_and_not_a_missing_file(storage_url: str) -> None:
    async with open_storage_client(
        StorageSection(), storage_url, ACCESS_KEY, SecretStr("another-secret")
    ) as client:
        storage = S3ObjectStorage(client, client, BUCKET)

        with pytest.raises(DependencyUnavailableError):
            await storage.size_of("uploads/size/x")


async def test_upload_is_signed_with_the_public_address() -> None:
    async with (
        open_api_client("http://storage:8333") as inner,
        open_api_client("https://files.recipes.ru") as public,
    ):
        ticket = await S3ObjectStorage(inner, public, BUCKET).presign_upload(
            "uploads/a/b", 5, timedelta(minutes=10)
        )

    assert ticket.method == "PUT"
    assert ticket.url.startswith(f"https://files.recipes.ru/{BUCKET}/uploads/a/b?")
    assert "X-Amz-Expires=600" in ticket.url
    assert "content-length" in ticket.url
    assert ticket.headers == {}


@pytest.fixture
async def worker(storage_url: str) -> AsyncIterator[S3Client]:
    async with open_worker_client(storage_url) as opened:
        yield opened


async def test_file_is_downloaded_to_disk(worker: S3Client, tmp_path: Path) -> None:
    content = os.urandom(3 * 1024 * 1024 + 5)
    await worker.put_object(Bucket=BUCKET, Key="uploads/down/x", Body=content)
    storage, target = S3ObjectStorage(worker, worker, BUCKET), tmp_path / "source"

    assert await storage.download("uploads/down/x", target, len(content)) == len(content)
    assert target.read_bytes() == content


async def test_missing_and_oversized_files_are_not_downloaded(
    worker: S3Client, tmp_path: Path
) -> None:
    await worker.put_object(Bucket=BUCKET, Key="uploads/down/big", Body=b"x" * 11)
    storage, target = S3ObjectStorage(worker, worker, BUCKET), tmp_path / "source"

    assert await storage.download("uploads/down/none", target, 10) is None
    assert await storage.download("uploads/down/big", target, 10) is None
    assert not target.exists()


async def test_stopped_storage_is_a_failure_for_every_call(tmp_path: Path) -> None:
    async with open_worker_client("http://127.0.0.1:1") as dead:
        storage = S3ObjectStorage(dead, dead, BUCKET)
        calls = [
            storage.size_of("images/x"),
            storage.download("images/x", tmp_path / "source", 10),
            storage.upload_variant("images/x", b"x"),
            storage.delete(["images/x"]),
        ]
        outcomes = await asyncio.gather(*calls, return_exceptions=True)

    assert [isinstance(outcome, DependencyUnavailableError) for outcome in outcomes] == [True] * 4


async def test_variant_is_stored_as_a_webp_to_be_cached_forever(worker: S3Client) -> None:
    storage = S3ObjectStorage(worker, worker, BUCKET)

    await storage.upload_variant("images/w/i/400.webp", b"webp")

    stored = await worker.head_object(Bucket=BUCKET, Key="images/w/i/400.webp")
    assert stored["ContentType"] == "image/webp"
    assert stored["CacheControl"] == "private, max-age=31536000, immutable"


async def test_more_files_than_one_call_takes_are_deleted(worker: S3Client) -> None:
    storage = S3ObjectStorage(worker, worker, BUCKET)
    await storage.upload_variant("images/many/0", b"x")
    await storage.upload_variant("images/many/1000", b"x")

    await storage.delete([f"images/many/{number}" for number in range(1001)])

    assert await storage.size_of("images/many/0") is None
    assert await storage.size_of("images/many/1000") is None


async def test_refused_deletion_is_a_failure(storage_url: str, worker: S3Client) -> None:
    await worker.put_object(Bucket=BUCKET, Key="images/kept/x", Body=b"x")
    async with open_api_client(storage_url) as api:
        with pytest.raises(DependencyUnavailableError):
            await S3ObjectStorage(api, api, BUCKET).delete(["images/kept/x"])

    assert await S3ObjectStorage(worker, worker, BUCKET).size_of("images/kept/x") == 1


async def test_folder_is_deleted_whole_and_its_neighbour_is_not(worker: S3Client) -> None:
    storage = S3ObjectStorage(worker, worker, BUCKET)
    names = [f"images/folder/{number}" for number in range(1100)]
    for start in range(0, len(names), 50):
        await asyncio.gather(
            *(
                worker.put_object(Bucket=BUCKET, Key=name, Body=b"x")
                for name in names[start : start + 50]
            )
        )
    await worker.put_object(Bucket=BUCKET, Key="images/folder-next/a", Body=b"x")

    assert await storage.delete_folder("images/folder/") == 1100

    assert not await storage.has_files("images/folder/")
    assert await storage.has_files("images/folder-next/")
    assert await storage.delete_folder("images/folder/") == 0


async def test_folders_are_listed_by_name(worker: S3Client) -> None:
    storage = S3ObjectStorage(worker, worker, BUCKET)
    for name in ("one/a/400.webp", "one/b/400.webp", "two/a/400.webp"):
        await worker.put_object(Bucket=BUCKET, Key=f"images/listing/{name}", Body=b"x")

    assert await storage.list_folders("images/listing/") == ["one", "two"]
    assert await storage.list_folders("images/nowhere/") == []


async def test_unreachable_storage_fails_every_folder_operation() -> None:
    async with open_worker_client("http://127.0.0.1:1") as client:
        storage = S3ObjectStorage(client, client, BUCKET)
        for call in (storage.delete_folder, storage.list_folders, storage.has_files):
            with pytest.raises(DependencyUnavailableError):
                await call("images/")
