from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING

from aiobotocore.config import AioConfig
from aiobotocore.session import get_session
from pydantic import SecretStr

from app.core.config import StorageSection

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client


def open_storage_client(
    settings: StorageSection, endpoint_url: str, access_key: str, secret_key: SecretStr
) -> AbstractAsyncContextManager[S3Client]:
    return get_session().create_client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=settings.region,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key.get_secret_value(),
        config=AioConfig(
            signature_version="s3v4",
            connect_timeout=settings.connect_timeout_seconds,
            read_timeout=settings.read_timeout_seconds,
            retries={"total_max_attempts": 2, "mode": "standard"},
            s3={"addressing_style": "path"},
        ),
    )
