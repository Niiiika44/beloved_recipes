from datetime import timedelta
from uuid import UUID

from app.modules.catalog.domain.enums import ImageSize
from app.modules.catalog.domain.exceptions import InvalidUploadSizeError

SOURCE_MAX_BYTES = 50 * 1024 * 1024
ESTIMATED_PENDING_BYTES = 500 * 1024
UPLOAD_URL_TTL = timedelta(minutes=10)
IMAGE_URL_TTL = timedelta(days=2)
ABANDONED_UPLOAD_AFTER = timedelta(days=1)
DETACHED_IMAGE_REST = timedelta(days=1)
IMAGE_MAX_ATTEMPTS = 12
IMAGE_TIMEOUT_ATTEMPTS = 2
IMAGE_RETRY_BASE = timedelta(seconds=30)
IMAGE_RETRY_MAX = timedelta(hours=1)
IMAGES_FOLDER = "images/"


def check_upload_size(declared_bytes: int) -> None:
    if declared_bytes < 1:
        raise InvalidUploadSizeError("not_positive")
    if declared_bytes > SOURCE_MAX_BYTES:
        raise InvalidUploadSizeError("too_large")


def upload_key(workspace_id: UUID, image_id: UUID) -> str:
    return f"uploads/{workspace_id}/{image_id}"


def workspace_folder(workspace_id: UUID) -> str:
    return f"{IMAGES_FOLDER}{workspace_id}/"


def variant_key(workspace_id: UUID, image_id: UUID, size: ImageSize) -> str:
    return f"{workspace_folder(workspace_id)}{image_id}/{size.value}.webp"


def retry_delay(attempts: int) -> timedelta:
    return min(IMAGE_RETRY_BASE * (1 << (attempts - 1)), IMAGE_RETRY_MAX)
