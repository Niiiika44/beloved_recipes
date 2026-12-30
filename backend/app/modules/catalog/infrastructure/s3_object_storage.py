import asyncio
from collections.abc import AsyncIterator, Collection, Generator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from botocore.exceptions import BotoCoreError, ClientError
from opentelemetry import trace
from opentelemetry.trace import SpanKind

from app.core.exceptions import DependencyUnavailableError
from app.modules.catalog.service.dto import UploadTicketDTO

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

DOWNLOAD_TIMEOUT_SECONDS = 60.0
DOWNLOAD_CHUNK_BYTES = 1024 * 1024
DELETE_KEYS_MAX = 1000
VARIANT_CONTENT_TYPE = "image/webp"
VARIANT_CACHE_CONTROL = "private, max-age=31536000, immutable"


class StorageUnavailableError(DependencyUnavailableError):
    pass


@contextmanager
def _guard() -> Generator[None]:
    try:
        yield
    except (BotoCoreError, ClientError, TimeoutError) as exc:
        raise StorageUnavailableError("Object storage is unavailable") from exc


@contextmanager
def _operation(name: str) -> Generator[None]:
    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span(f"storage.{name}", kind=SpanKind.CLIENT), _guard():
        yield


def _is_missing(error: ClientError) -> bool:
    return error.response["ResponseMetadata"]["HTTPStatusCode"] == 404


class S3ObjectStorage:
    def __init__(self, client: S3Client, signing_client: S3Client, bucket: str):
        self._client = client
        self._signing_client = signing_client
        self._bucket = bucket

    async def presign_upload(self, key: str, size: int, ttl: timedelta) -> UploadTicketDTO:
        with _guard():
            url = await self._signing_client.generate_presigned_url(
                "put_object",
                Params={"Bucket": self._bucket, "Key": key, "ContentLength": size},
                ExpiresIn=int(ttl.total_seconds()),
            )
        return UploadTicketDTO(method="PUT", url=url, headers={})

    async def size_of(self, key: str) -> int | None:
        with _operation("size_of"):
            try:
                found = await self._client.head_object(Bucket=self._bucket, Key=key)
            except ClientError as exc:
                if _is_missing(exc):
                    return None
                raise
        return found["ContentLength"]

    async def download(self, key: str, target: Path, max_bytes: int) -> int | None:
        with _operation("download"):
            async with asyncio.timeout(DOWNLOAD_TIMEOUT_SECONDS):
                try:
                    found = await self._client.get_object(Bucket=self._bucket, Key=key)
                except ClientError as exc:
                    if _is_missing(exc):
                        return None
                    raise
                async with found["Body"] as body:
                    if found["ContentLength"] > max_bytes:
                        return None
                    with await asyncio.to_thread(target.open, "wb") as file:
                        async for chunk in body.iter_chunks(DOWNLOAD_CHUNK_BYTES):
                            await asyncio.to_thread(file.write, chunk)
        return found["ContentLength"]

    async def upload_variant(self, key: str, content: bytes) -> None:
        with _operation("upload_variant"):
            await self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=content,
                ContentType=VARIANT_CONTENT_TYPE,
                CacheControl=VARIANT_CACHE_CONTROL,
            )

    async def delete(self, keys: Collection[str]) -> None:
        ordered = list(keys)
        for start in range(0, len(ordered), DELETE_KEYS_MAX):
            batch = ordered[start : start + DELETE_KEYS_MAX]
            with _operation("delete"):
                answer = await self._client.delete_objects(
                    Bucket=self._bucket,
                    Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
                )
            if answer.get("Errors"):
                raise StorageUnavailableError("Object storage did not delete some files")

    async def delete_folder(self, prefix: str) -> int:
        deleted = 0
        async for keys in self._pages(prefix):
            await self.delete(keys)
            deleted += len(keys)
        return deleted

    async def _pages(self, prefix: str) -> AsyncIterator[list[str]]:
        with _guard():
            pages = self._client.get_paginator("list_objects_v2").paginate(
                Bucket=self._bucket, Prefix=prefix
            )
            async for page in pages:
                yield [found["Key"] for found in page.get("Contents", [])]

    async def list_folders(self, prefix: str) -> list[str]:
        with _operation("list_folders"):
            pages = self._client.get_paginator("list_objects_v2").paginate(
                Bucket=self._bucket, Prefix=prefix, Delimiter="/"
            )
            return [
                found["Prefix"].removeprefix(prefix).removesuffix("/")
                async for page in pages
                for found in page.get("CommonPrefixes", [])
            ]

    async def has_files(self, prefix: str) -> bool:
        with _operation("has_files"):
            page = await self._client.list_objects_v2(Bucket=self._bucket, Prefix=prefix, MaxKeys=1)
        return bool(page.get("Contents"))
