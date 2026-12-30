import asyncio
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from catalog_fakes import (
    FakeCatalogAudit,
    FakeCatalogUnitOfWork,
    FakeImages,
    FakeImageTelemetry,
    FakeIngredients,
    FakeObjectStorage,
)

from app.modules.catalog.domain.enums import ImageSize
from app.modules.catalog.domain.images import (
    IMAGE_MAX_ATTEMPTS,
    retry_delay,
    upload_key,
    variant_key,
)
from app.modules.catalog.service.dto import ImageJobDTO, ProcessedImageDTO
from app.modules.catalog.service.exceptions import ImageRejectedError
from app.modules.catalog.service.image_processing import ImageProcessingService

LEASE = timedelta(seconds=180)
PROCESSED = ProcessedImageDTO(1280, 960, {ImageSize.SMALL: b"small", ImageSize.LARGE: b"large-one"})


class FakeProcessor:
    def __init__(self, uow: FakeCatalogUnitOfWork) -> None:
        self.uow = uow
        self.failure: Exception | None = None
        self.sources: list[Path] = []

    async def process(self, source: Path) -> ProcessedImageDTO:
        assert not self.uow.is_open
        assert await asyncio.to_thread(source.read_bytes) == b"photo"
        self.sources.append(source)
        if self.failure is not None:
            raise self.failure
        return PROCESSED


class Darkroom:
    def __init__(self) -> None:
        self.workspace_id = uuid.uuid7()
        self.images = FakeImages()
        self.uow = FakeCatalogUnitOfWork(FakeIngredients(), images=self.images)
        self.storage = FakeObjectStorage(self.uow)
        self.processor = FakeProcessor(self.uow)
        self.audit = FakeCatalogAudit()
        self.telemetry = FakeImageTelemetry()
        self.service = ImageProcessingService(
            self.uow, self.storage, self.processor, self.audit, self.telemetry, batch=2, lease=LEASE
        )

    def queue(self, attempts: int = 1, content: bytes | None = b"photo") -> uuid.UUID:
        job = ImageJobDTO(uuid.uuid7(), self.workspace_id, attempts)
        self.images.jobs.append(job)
        if content is not None:
            self.storage.files[self.source(job.id)] = content
        return job.id

    def source(self, image_id: uuid.UUID) -> str:
        return upload_key(self.workspace_id, image_id)

    def rejected(self, image_id: uuid.UUID, reason: str) -> bool:
        return (
            self.images.failed == [(image_id, reason)]
            and self.telemetry.attempts == [("failed", reason)]
            and self.images.retried == []
            and self.audit.events == [("image_rejected", self.workspace_id, image_id, reason)]
        )

    def postponed(self, image_id: uuid.UUID, error: str, attempts: int = 1) -> bool:
        return (
            self.images.retried == [(image_id, retry_delay(attempts), error)]
            and self.telemetry.attempts == [("retry", error)]
            and self.images.failed == []
            and self.audit.events == []
        )


@pytest.fixture
def darkroom() -> Darkroom:
    return Darkroom()


async def test_photo_becomes_two_files_and_its_source_goes(darkroom: Darkroom) -> None:
    image_id = darkroom.queue()

    assert await darkroom.service.process_batch() == 1

    prefix = f"images/{darkroom.workspace_id}/{image_id}"
    assert darkroom.storage.files == {
        f"{prefix}/400.webp": b"small",
        f"{prefix}/1280.webp": b"large-one",
    }
    assert darkroom.images.ready == [(image_id, 14, 1280, 960)]
    assert darkroom.audit.events == [
        ("image_processed", darkroom.workspace_id, image_id, 1280, 960, 14)
    ]
    assert darkroom.images.claims == [(2, LEASE)]
    assert darkroom.telemetry.attempts == [("ready", None)]
    assert len(darkroom.telemetry.durations) == 1


async def test_downloaded_source_does_not_stay_on_disk(darkroom: Darkroom) -> None:
    darkroom.queue()
    darkroom.queue()
    darkroom.processor.failure = ImageRejectedError("decode_error")

    await darkroom.service.process_batch()

    assert len(darkroom.processor.sources) == 2
    assert not any(source.parent.exists() for source in darkroom.processor.sources)


async def test_empty_queue_takes_nothing(darkroom: Darkroom) -> None:
    assert await darkroom.service.process_batch() == 0


async def test_missing_source_is_a_rejection(darkroom: Darkroom) -> None:
    image_id = darkroom.queue(content=None)

    await darkroom.service.process_batch()

    assert darkroom.rejected(image_id, "not_uploaded")


@pytest.mark.parametrize("reason", ["unsupported_format", "too_many_pixels", "decode_error"])
async def test_bad_file_is_not_tried_again(darkroom: Darkroom, reason: str) -> None:
    image_id = darkroom.queue()
    error = ImageRejectedError("decode_error")
    error.reason = reason  # type: ignore[assignment]
    darkroom.processor.failure = error

    await darkroom.service.process_batch()

    assert darkroom.rejected(image_id, reason)


async def test_slow_file_is_tried_once_more(darkroom: Darkroom) -> None:
    image_id = darkroom.queue(attempts=1)
    darkroom.processor.failure = ImageRejectedError("timeout")

    await darkroom.service.process_batch()

    assert darkroom.postponed(image_id, "timeout")


async def test_file_slow_twice_is_rejected(darkroom: Darkroom) -> None:
    image_id = darkroom.queue(attempts=2)
    darkroom.processor.failure = ImageRejectedError("timeout")

    await darkroom.service.process_batch()

    assert darkroom.rejected(image_id, "timeout")


@pytest.mark.parametrize("operation", ["download", "upload_variant"])
async def test_unavailable_storage_postpones_the_image(darkroom: Darkroom, operation: str) -> None:
    image_id = darkroom.queue(attempts=3)
    darkroom.storage.failing = {operation}

    await darkroom.service.process_batch()

    assert darkroom.postponed(image_id, "storage_unavailable", attempts=3)
    assert darkroom.source(image_id) in darkroom.storage.files


async def test_last_attempt_ends_in_a_rejection(darkroom: Darkroom) -> None:
    image_id = darkroom.queue(attempts=IMAGE_MAX_ATTEMPTS)
    darkroom.storage.failing = {"download"}

    await darkroom.service.process_batch()

    assert darkroom.rejected(image_id, "storage_unavailable")


async def test_image_that_keeps_killing_the_worker_is_given_up(darkroom: Darkroom) -> None:
    image_id = darkroom.queue(attempts=IMAGE_MAX_ATTEMPTS + 1)

    await darkroom.service.process_batch()

    assert darkroom.rejected(image_id, "attempts_exhausted")
    assert darkroom.processor.sources == []


async def test_unexpected_error_postpones_and_does_not_stop_the_batch(darkroom: Darkroom) -> None:
    broken = darkroom.queue()
    darkroom.processor.failure = RuntimeError("bug")
    missing = darkroom.queue(content=None)

    assert await darkroom.service.process_batch() == 2

    assert darkroom.images.retried == [(broken, retry_delay(1), "unexpected")]
    assert darkroom.images.failed == [(missing, "not_uploaded")]


async def test_source_that_cannot_be_deleted_does_not_spoil_a_ready_image(
    darkroom: Darkroom,
) -> None:
    image_id = darkroom.queue()
    darkroom.storage.failing = {"delete"}

    await darkroom.service.process_batch()

    assert [ready[0] for ready in darkroom.images.ready] == [image_id]
    assert darkroom.images.retried == []


async def test_image_finished_by_someone_else_is_not_reported(darkroom: Darkroom) -> None:
    darkroom.queue()
    darkroom.images.still_pending = False

    await darkroom.service.process_batch()

    assert darkroom.audit.events == []
    assert darkroom.storage.deleted == []
    assert darkroom.telemetry.attempts == [("skipped", "no_longer_pending")]


def test_delays_grow_to_an_hour() -> None:
    assert [retry_delay(attempt).total_seconds() for attempt in (1, 2, 3, 8, 12)] == [
        30,
        60,
        120,
        3600,
        3600,
    ]


def test_variant_keys_name_the_workspace_the_image_and_the_size() -> None:
    workspace_id, image_id = uuid.uuid7(), uuid.uuid7()

    assert variant_key(workspace_id, image_id, ImageSize.LARGE) == (
        f"images/{workspace_id}/{image_id}/1280.webp"
    )
