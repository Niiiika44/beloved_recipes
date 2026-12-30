import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from catalog_fakes import FakeCatalogAudit, FakeImageUrls
from seaweed import BUCKET, open_worker_client
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from structlog.testing import capture_logs

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.exceptions import DependencyUnavailableError
from app.modules.catalog.domain.enums import ImageSize, ImageStatus
from app.modules.catalog.domain.exceptions import UnknownImageError
from app.modules.catalog.domain.images import variant_key
from app.modules.catalog.infrastructure.identity_workspace_deletions import (
    IdentityWorkspaceDeletions,
)
from app.modules.catalog.infrastructure.models import Image, Recipe
from app.modules.catalog.infrastructure.repositories.images import SqlImageRepository
from app.modules.catalog.infrastructure.repositories.recipes import SqlRecipeRepository
from app.modules.catalog.infrastructure.s3_object_storage import S3ObjectStorage
from app.modules.catalog.infrastructure.uow import SqlAlchemyCatalogUnitOfWork
from app.modules.catalog.service import image_cleanup
from app.modules.catalog.service.dto import RecipeInputDTO
from app.modules.catalog.service.image_cleanup import (
    delete_abandoned_uploads,
    delete_detached_images,
    delete_files_of_deleted_workspaces,
    reconcile_storage,
)
from app.modules.catalog.service.recipes import create_recipe
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.infrastructure.models import (
    DeletedWorkspace,
    Membership,
    User,
    Workspace,
)
from app.modules.identity.infrastructure.uow import SqlAlchemyUnitOfWork
from app.modules.identity.service.dto import WorkspaceAccessDTO

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

Factory = async_sessionmaker[AsyncSession]
OLD = func.now() - timedelta(days=1, minutes=1)
RECENT = func.now() - timedelta(hours=23)


class FailingDeletes(S3ObjectStorage):
    async def delete(self, keys: Any) -> None:
        raise DependencyUnavailableError("down")


class House:
    def __init__(self, factory: Factory, client: S3Client, access: WorkspaceAccessDTO) -> None:
        self.factory = factory
        self.client = client
        self.access = access
        self.storage = S3ObjectStorage(client, client, BUCKET)
        self.deletions = IdentityWorkspaceDeletions(SqlAlchemyUnitOfWork(factory))

    def uow(self) -> SqlAlchemyCatalogUnitOfWork:
        return SqlAlchemyCatalogUnitOfWork(self.factory)

    async def image(
        self, status: ImageStatus = ImageStatus.READY, at: Any = OLD, **values: Any
    ) -> uuid.UUID:
        workspace_id = self.access.workspace_id
        async with self.factory() as session:
            image = Image(
                workspace_id=workspace_id,
                declared_bytes=1,
                status=status,
                **{"created_at": at, "updated_at": at, **values},
            )
            session.add(image)
            await session.commit()
            image_id: uuid.UUID = image.id
        for size in ImageSize:
            await self.put(variant_key(workspace_id, image_id, size))
        return image_id

    async def put(self, key: str) -> None:
        await self.client.put_object(Bucket=BUCKET, Key=key, Body=b"x")

    async def recipe(self, image_id: uuid.UUID) -> None:
        async with self.factory() as session:
            session.add(
                Recipe(
                    workspace_id=self.access.workspace_id,
                    title="Рамен",
                    search_title=" рамен",
                    instructions="",
                    image_id=image_id,
                )
            )
            await session.commit()

    async def statuses(self) -> dict[uuid.UUID, ImageStatus]:
        async with self.factory() as session:
            rows = await session.execute(select(Image.id, Image.status))
            return {row.id: row.status for row in rows}

    async def files(self, workspace_id: uuid.UUID | None = None) -> set[str]:
        prefix = f"images/{workspace_id or self.access.workspace_id}/"
        listed = await self.client.list_objects_v2(Bucket=BUCKET, Prefix=prefix)
        return {item["Key"].removeprefix(prefix) for item in listed.get("Contents", [])}

    async def note(self, finished: Any = None) -> uuid.UUID:
        workspace_id = uuid.uuid7()
        async with self.factory() as session:
            session.add(DeletedWorkspace(workspace_id=workspace_id, files_deleted_at=finished))
            await session.commit()
        await self.put(f"images/{workspace_id}/a/400.webp")
        return workspace_id

    async def notes(self) -> dict[uuid.UUID, bool]:
        async with self.factory() as session:
            rows = await session.execute(
                select(DeletedWorkspace.workspace_id, DeletedWorkspace.files_deleted_at)
            )
            return {row[0]: row[1] is not None for row in rows}


@pytest.fixture
async def house(migrated_schema: None, storage_url: str) -> AsyncIterator[House]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    factory = get_session_factory()
    async with factory() as session:
        user = User(email="cook@example.com", display_name="Cook", nickname="cook")
        workspace = Workspace(name="Дом")
        session.add_all([user, workspace])
        await session.flush()
        session.add(
            Membership(user_id=user.id, workspace_id=workspace.id, role=WorkspaceRole.OWNER)
        )
        await session.commit()
        access = WorkspaceAccessDTO(
            workspace_id=workspace.id, user_id=user.id, role=WorkspaceRole.OWNER
        )

    async with open_worker_client(storage_url) as client:
        yield House(factory, client, access)
        async for page in client.get_paginator("list_objects_v2").paginate(
            Bucket=BUCKET, Prefix="images/"
        ):
            for item in page.get("Contents", []):
                await client.delete_object(Bucket=BUCKET, Key=item["Key"])

    async with get_engine().begin() as connection:
        await connection.execute(text("DELETE FROM workspaces"))
        await connection.execute(text("DELETE FROM users"))
        await connection.execute(text("DELETE FROM deleted_workspaces"))
    await dispose_engine()


@pytest.fixture
def _small_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image_cleanup, "CLEANUP_BATCH", 2)


@pytest.mark.usefixtures("_small_batches")
async def test_only_uploads_abandoned_a_day_ago_are_removed(house: House) -> None:
    for _ in range(5):
        await house.image(ImageStatus.AWAITING_UPLOAD)
    recent = await house.image(ImageStatus.AWAITING_UPLOAD, at=RECENT)
    queued = await house.image(ImageStatus.PENDING)

    await delete_abandoned_uploads(house.uow())

    assert await house.statuses() == {
        recent: ImageStatus.AWAITING_UPLOAD,
        queued: ImageStatus.PENDING,
    }


async def test_abandoned_upload_of_a_recipe_becomes_failed(house: House) -> None:
    image_id = await house.image(ImageStatus.AWAITING_UPLOAD)
    await house.recipe(image_id)

    await delete_abandoned_uploads(house.uow())

    async with house.factory() as session:
        stored = await session.execute(select(Image.status, Image.last_error))
        assert tuple(stored.one()) == (ImageStatus.FAILED, "not_uploaded")


@pytest.mark.usefixtures("_small_batches")
async def test_detached_images_go_with_their_files_and_the_rest_stays(house: House) -> None:
    used = [await house.image() for _ in range(3)]
    for image_id in used:
        await house.recipe(image_id)
    for status in (ImageStatus.READY, ImageStatus.FAILED, ImageStatus.READY, ImageStatus.DELETING):
        await house.image(status)
    kept = dict.fromkeys(used, ImageStatus.READY)
    for status, at in (
        (ImageStatus.READY, RECENT),
        (ImageStatus.PENDING, OLD),
        (ImageStatus.AWAITING_UPLOAD, OLD),
    ):
        kept[await house.image(status, at=at)] = status

    await delete_detached_images(house.uow(), house.storage)

    assert await house.statuses() == kept
    assert await house.files() == {
        f"{image_id}/{size.value}.webp" for image_id in kept for size in ImageSize
    }


async def test_image_waits_for_the_storage_to_delete_its_files(house: House) -> None:
    image_id = await house.image()

    with pytest.raises(DependencyUnavailableError):
        await delete_detached_images(
            house.uow(), FailingDeletes(house.client, house.client, BUCKET)
        )
    assert await house.statuses() == {image_id: ImageStatus.DELETING}

    await delete_detached_images(house.uow(), house.storage)
    assert await house.statuses() == {}
    assert await house.files() == set()


async def test_marked_image_of_a_recipe_is_a_bug_that_deletes_nothing(house: House) -> None:
    image_id = await house.image(ImageStatus.DELETING)
    await house.recipe(image_id)
    detached = await house.image()

    with capture_logs() as logs:
        await delete_detached_images(house.uow(), house.storage)

    assert await house.statuses() == {image_id: ImageStatus.DELETING}
    assert len(await house.files()) == len(ImageSize)
    [conflict] = [entry for entry in logs if entry["event"] == "image_cleanup_conflict"]
    assert (conflict["log_level"], conflict["image_id"]) == ("error", str(image_id))
    assert str(detached) not in str(conflict)


def _recipe(image_id: uuid.UUID) -> RecipeInputDTO:
    return RecipeInputDTO("Рамен", "", None, (), image_id=image_id)


async def _attach(house: House, image_id: uuid.UUID) -> object:
    return await create_recipe(
        house.access, _recipe(image_id), house.uow(), FakeCatalogAudit(), FakeImageUrls()
    )


async def test_cleanup_goes_round_an_image_being_attached(house: House) -> None:
    attached, detached = await house.image(), await house.image()
    async with house.uow() as saving:
        assert await saving.images.lock_attachable(house.access.workspace_id, attached)
        await saving.recipes.create(
            house.access.workspace_id, house.access.user_id, _recipe(attached), " рамен"
        )

        async with asyncio.timeout(3):
            await delete_detached_images(house.uow(), house.storage)
        await saving.commit()

    assert await house.statuses() == {attached: ImageStatus.READY}
    assert detached not in await house.statuses()
    assert len(await house.files()) == len(ImageSize)


class Meeting:
    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self.opened = asyncio.Event()

    async def hold(self) -> None:
        self.reached.set()
        async with asyncio.timeout(5):
            await self.opened.wait()


async def _until_someone_waits_for_a_lock(factory: Factory) -> None:
    async with asyncio.timeout(5), factory() as session:
        while not await session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE wait_event_type = 'Lock' AND datname = current_database()"
            )
        ):
            await session.rollback()
            await asyncio.sleep(0.01)


async def test_recipe_taking_an_image_being_cleaned_finds_it_unknown(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    image_id = await house.image()
    meeting = Meeting()
    check = SqlRecipeRepository.find_used_images

    async def held(self: SqlRecipeRepository, image_ids: Any) -> set[uuid.UUID]:
        if not meeting.reached.is_set():
            await meeting.hold()
        return await check(self, image_ids)

    monkeypatch.setattr(SqlRecipeRepository, "find_used_images", held)
    cleaning = asyncio.create_task(delete_detached_images(house.uow(), house.storage))
    await asyncio.wait_for(meeting.reached.wait(), 5)
    attaching = asyncio.create_task(_attach(house, image_id))
    try:
        await _until_someone_waits_for_a_lock(house.factory)
    finally:
        meeting.opened.set()
        outcomes = await asyncio.gather(cleaning, attaching, return_exceptions=True)

    assert outcomes[0] is None
    assert isinstance(outcomes[1], UnknownImageError)
    assert await house.statuses() == {}


async def test_image_attached_between_the_look_and_the_lock_is_spared(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    image_id = await house.image()
    await house.recipe(image_id)

    async def seen_before_the_recipe(
        self: SqlImageRepository, rest: timedelta, limit: int
    ) -> list[uuid.UUID]:
        return [image_id]

    monkeypatch.setattr(SqlImageRepository, "lock_detached", seen_before_the_recipe)

    await delete_detached_images(house.uow(), house.storage)

    assert await house.statuses() == {image_id: ImageStatus.READY}
    assert len(await house.files()) == len(ImageSize)


async def test_files_of_a_deleted_workspace_go_and_the_neighbours_stay(house: House) -> None:
    await house.image()
    workspace_id = await house.note()

    await delete_files_of_deleted_workspaces(house.deletions, house.storage)

    assert await house.files(workspace_id) == set()
    assert len(await house.files()) == len(ImageSize)
    assert await house.notes() == {workspace_id: True}


async def test_note_stays_until_the_files_are_deleted(house: House) -> None:
    workspace_id = await house.note()

    with pytest.raises(DependencyUnavailableError):
        await delete_files_of_deleted_workspaces(
            house.deletions, FailingDeletes(house.client, house.client, BUCKET)
        )

    assert await house.notes() == {workspace_id: False}


async def test_reconciliation_deletes_late_files_and_forgets_old_notes(house: House) -> None:
    late = await house.note(finished=func.now() - timedelta(days=29))
    old = await house.note(finished=func.now() - timedelta(days=31))
    unfinished = await house.note()

    with capture_logs() as logs:
        await reconcile_storage(house.deletions, house.storage)

    assert await house.notes() == {late: True, unfinished: False}
    assert await house.files(late) == await house.files(old) == set()
    assert len(await house.files(unfinished)) == 1
    assert [entry for entry in logs if entry["log_level"] == "error"] == []


async def test_files_of_nobody_are_reported_and_kept(house: House) -> None:
    await house.image()
    await house.note()
    orphan = uuid.uuid7()
    await house.put(f"images/{orphan}/a/400.webp")
    await house.put("images/strange/a.webp")

    with capture_logs() as logs:
        await reconcile_storage(house.deletions, house.storage)

    errors = [entry for entry in logs if entry["log_level"] == "error"]
    assert {entry["event"] for entry in errors} == {"image_orphan_prefix"}
    assert {entry["prefix"] for entry in errors} == {f"images/{orphan}/", "images/strange/"}
    assert len(await house.files(orphan)) == 1


async def test_workspace_created_after_the_listing_is_not_an_orphan(house: House) -> None:
    calls: list[str] = []

    class Watched(S3ObjectStorage):
        async def list_folders(self, prefix: str) -> list[str]:
            calls.append("list")
            return await super().list_folders(prefix)

    class Deletions(IdentityWorkspaceDeletions):
        async def find_unknown(self, workspace_ids: Any) -> set[uuid.UUID]:
            calls.append("ask")
            return await super().find_unknown(workspace_ids)

    await reconcile_storage(
        Deletions(SqlAlchemyUnitOfWork(house.factory)),
        Watched(house.client, house.client, BUCKET),
    )

    assert calls == ["list", "ask"]


async def test_two_cleanups_at_once_do_not_disturb_each_other(house: House) -> None:
    for _ in range(4):
        await house.image()

    await asyncio.gather(*(delete_detached_images(house.uow(), house.storage) for _ in range(2)))

    assert await house.statuses() == {}
    assert await house.files() == set()


async def test_released_image_waits_a_day_from_its_release(house: House) -> None:
    image_id = await house.image()
    async with house.factory() as session:
        await session.execute(update(Image).values(updated_at=OLD))
        await session.commit()
    async with house.uow() as uow:
        await uow.images.release(image_id)
        await uow.commit()

    await delete_detached_images(house.uow(), house.storage)

    assert await house.statuses() == {image_id: ImageStatus.READY}
