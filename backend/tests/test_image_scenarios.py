import uuid
from collections.abc import Callable

import pytest
from catalog_fakes import (
    FakeCatalogAudit,
    FakeCatalogLimiter,
    FakeCatalogUnitOfWork,
    FakeGuard,
    FakeImages,
    FakeImageUrls,
    FakeIngredients,
    FakeObjectStorage,
)

from app.core.exceptions import (
    DependencyUnavailableError,
    QuotaExceededError,
    RateLimitedError,
    WorkspaceNotFoundError,
)
from app.modules.catalog.domain.enums import ImageStatus
from app.modules.catalog.domain.exceptions import (
    ImageNotFoundError,
    ImageNotUploadableError,
    ImageNotUploadedError,
    InvalidUploadSizeError,
)
from app.modules.catalog.domain.images import (
    ESTIMATED_PENDING_BYTES,
    SOURCE_MAX_BYTES,
    UPLOAD_URL_TTL,
    upload_key,
)
from app.modules.catalog.domain.limits import IMAGE_UPLOAD_LIMIT
from app.modules.catalog.domain.quotas import IMAGE_BYTES_PER_WORKSPACE
from app.modules.catalog.service.dto import ImageDTO, ImageUrlsDTO, UploadRequestResultDTO
from app.modules.catalog.service.images import complete_upload, get_image, request_upload
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.service.dto import WorkspaceAccessDTO


class Studio:
    def __init__(self, retry_after: int | None = None) -> None:
        self.access = WorkspaceAccessDTO(
            workspace_id=uuid.uuid7(), user_id=uuid.uuid7(), role=WorkspaceRole.MEMBER
        )
        self.images = FakeImages()
        self.guard = FakeGuard()
        self.uow = FakeCatalogUnitOfWork(FakeIngredients(), guard=self.guard, images=self.images)
        self.storage = FakeObjectStorage(self.uow)
        self.limiter = FakeCatalogLimiter(retry_after)
        self.audit = FakeCatalogAudit()

    def own(
        self, status: ImageStatus = ImageStatus.AWAITING_UPLOAD, file_size: int | None = None
    ) -> ImageDTO:
        image = self.images.keep(self.access.workspace_id, status)
        if file_size is not None:
            self.storage.sizes[self.key(image.id)] = file_size
        return image

    def key(self, image_id: uuid.UUID) -> str:
        return upload_key(self.access.workspace_id, image_id)

    def status(self, image_id: uuid.UUID) -> ImageStatus:
        return self.images.stored[image_id][1].status

    async def request(
        self, declared_bytes: int = 1024, quota: int = IMAGE_BYTES_PER_WORKSPACE
    ) -> UploadRequestResultDTO:
        return await request_upload(
            self.access, declared_bytes, self.uow, self.limiter, self.storage, self.audit, quota
        )

    async def complete(self, image_id: uuid.UUID) -> ImageDTO:
        return await complete_upload(self.access, image_id, self.uow, self.storage)


@pytest.fixture
def studio() -> Studio:
    return Studio()


async def test_request_makes_an_awaiting_image_and_signs_its_exact_upload(studio: Studio) -> None:
    requested = await studio.request(4321)

    [(workspace_id, image)] = studio.images.stored.values()
    assert workspace_id == studio.access.workspace_id
    assert image == ImageDTO(requested.image_id, ImageStatus.AWAITING_UPLOAD, 4321)
    assert studio.storage.signed == [
        (f"uploads/{workspace_id}/{requested.image_id}", 4321, UPLOAD_URL_TTL)
    ]
    assert studio.audit.events == [
        ("image_upload_requested", workspace_id, studio.access.user_id, requested.image_id)
    ]


async def test_upload_is_signed_only_after_the_image_is_committed(studio: Studio) -> None:
    await studio.request()

    assert studio.storage.commits_at_signing == [1]


@pytest.mark.parametrize("size", [1, SOURCE_MAX_BYTES])
async def test_sizes_on_the_border_are_accepted(studio: Studio, size: int) -> None:
    await studio.request(size)

    assert len(studio.images.stored) == 1


@pytest.mark.parametrize(
    ("size", "reason"),
    [(0, "not_positive"), (-1, "not_positive"), (SOURCE_MAX_BYTES + 1, "too_large")],
)
async def test_impossible_size_is_refused_before_anything_else(
    studio: Studio, size: int, reason: str
) -> None:
    with pytest.raises(InvalidUploadSizeError) as refused:
        await studio.request(size)

    assert (refused.value.reason, refused.value.loc) == (reason, ("declared_bytes",))
    assert studio.limiter.hits == []
    assert studio.images.stored == {}


async def test_uploads_are_counted_per_workspace(studio: Studio) -> None:
    await studio.request()

    assert studio.limiter.hits == [
        (f"image_upload:{studio.access.workspace_id}", IMAGE_UPLOAD_LIMIT)
    ]
    assert (IMAGE_UPLOAD_LIMIT.limit, IMAGE_UPLOAD_LIMIT.window.days) == (100, 1)


async def test_too_frequent_uploads_are_refused() -> None:
    studio = Studio(retry_after=77)

    with pytest.raises(RateLimitedError) as refused:
        await studio.request()

    assert refused.value.retry_after_seconds == 77
    assert studio.images.stored == {}
    assert studio.storage.signed == []


async def test_waiting_images_take_their_estimate_of_the_quota(studio: Studio) -> None:
    studio.own()
    studio.own(ImageStatus.PENDING)

    await studio.request(quota=3 * ESTIMATED_PENDING_BYTES)
    with pytest.raises(QuotaExceededError) as refused:
        await studio.request(quota=4 * ESTIMATED_PENDING_BYTES - 1)

    assert refused.value.quota == "image_bytes"
    assert len(studio.images.stored) == 3
    assert len(studio.storage.signed) == 1


async def test_quota_is_two_hundred_and_fifty_megabytes() -> None:
    assert IMAGE_BYTES_PER_WORKSPACE == 250 * 1024 * 1024


async def test_uploaded_file_puts_the_image_in_the_queue(studio: Studio) -> None:
    image = studio.own(file_size=1024)

    completed = await studio.complete(image.id)

    assert completed == ImageDTO(image.id, ImageStatus.PENDING, 1024)
    assert studio.status(image.id) is ImageStatus.PENDING
    assert studio.uow.commits == 1


async def test_second_completion_neither_asks_the_storage_nor_queues_again(studio: Studio) -> None:
    image = studio.own(file_size=1024)

    first = await studio.complete(image.id)
    second = await studio.complete(image.id)

    assert first == second
    assert studio.images.marked == [image.id]
    assert studio.storage.asked == [studio.key(image.id)]


async def test_processed_image_is_completed_already(studio: Studio) -> None:
    image = studio.own(ImageStatus.READY)

    assert await studio.complete(image.id) == image
    assert studio.storage.asked == []


@pytest.mark.parametrize("size", [None, 1023, 1025])
async def test_missing_or_different_file_leaves_the_image_waiting(
    studio: Studio, size: int | None
) -> None:
    image = studio.own(file_size=size)

    with pytest.raises(ImageNotUploadedError):
        await studio.complete(image.id)

    assert studio.status(image.id) is ImageStatus.AWAITING_UPLOAD
    assert studio.uow.commits == 0


async def test_unavailable_storage_leaves_the_image_waiting(studio: Studio) -> None:
    image = studio.own(file_size=1024)
    studio.storage.failure = DependencyUnavailableError("down")

    with pytest.raises(DependencyUnavailableError):
        await studio.complete(image.id)

    assert studio.status(image.id) is ImageStatus.AWAITING_UPLOAD


@pytest.mark.parametrize("status", [ImageStatus.FAILED, ImageStatus.DELETING])
async def test_finished_image_cannot_be_completed(studio: Studio, status: ImageStatus) -> None:
    image = studio.own(status, file_size=1024)

    with pytest.raises(ImageNotUploadableError):
        await studio.complete(image.id)

    assert studio.storage.asked == []


async def test_member_removed_during_the_check_queues_nothing(studio: Studio) -> None:
    image = studio.own(file_size=1024)

    def remove_member() -> None:
        studio.guard.member = False

    studio.storage.on_size_of = remove_member

    with pytest.raises(WorkspaceNotFoundError):
        await studio.complete(image.id)

    assert studio.status(image.id) is ImageStatus.AWAITING_UPLOAD
    assert studio.uow.commits == 0


def _dropped(studio: Studio, image_id: uuid.UUID) -> None:
    del studio.images.stored[image_id]


def _deleting(studio: Studio, image_id: uuid.UUID) -> None:
    studio.images.set_status(image_id, ImageStatus.DELETING)


@pytest.mark.parametrize(
    ("change", "error"),
    [(_dropped, ImageNotFoundError), (_deleting, ImageNotUploadableError)],
)
async def test_image_taken_away_during_the_check_is_not_answered_as_queued(
    studio: Studio, change: Callable[[Studio, uuid.UUID], None], error: type[Exception]
) -> None:
    image = studio.own(file_size=1024)
    studio.storage.on_size_of = lambda: change(studio, image.id)

    with pytest.raises(error):
        await studio.complete(image.id)


async def test_image_completed_meanwhile_is_answered_as_it_is(studio: Studio) -> None:
    image = studio.own(file_size=1024)
    studio.storage.on_size_of = lambda: studio.images.set_status(image.id, ImageStatus.READY)

    assert (await studio.complete(image.id)).status is ImageStatus.READY
    assert studio.uow.commits == 0


async def test_image_of_another_workspace_is_not_found(studio: Studio) -> None:
    theirs = studio.images.keep(uuid.uuid7())

    with pytest.raises(ImageNotFoundError):
        await get_image(studio.access, theirs.id, studio.uow, FakeImageUrls())
    with pytest.raises(ImageNotFoundError):
        await studio.complete(theirs.id)

    assert studio.storage.asked == []


async def test_own_image_is_read_without_locks(studio: Studio) -> None:
    image = studio.own()

    assert await get_image(studio.access, image.id, studio.uow, FakeImageUrls()) == image
    assert studio.guard.calls == []


async def test_both_changes_lock_the_workspace(studio: Studio) -> None:
    await studio.request()
    await studio.complete(studio.own(file_size=1024).id)

    assert studio.guard.calls == ["lock_workspace", "hold_membership"] * 2


@pytest.mark.parametrize("status", list(ImageStatus))
async def test_only_a_ready_image_has_addresses(studio: Studio, status: ImageStatus) -> None:
    image = studio.own(status)

    shown = await get_image(studio.access, image.id, studio.uow, FakeImageUrls())

    addresses = ImageUrlsDTO(small=f"small/{image.id}", large=f"large/{image.id}")
    assert shown.urls == (addresses if status is ImageStatus.READY else None)
