from uuid import UUID

import structlog

from app.modules.catalog.domain.enums import ImageSize
from app.modules.catalog.domain.images import (
    ABANDONED_UPLOAD_AFTER,
    DETACHED_IMAGE_REST,
    IMAGES_FOLDER,
    variant_key,
    workspace_folder,
)
from app.modules.catalog.service.ports.object_storage import ObjectStorage
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.catalog.service.ports.workspace_deletions import WorkspaceDeletions

logger = structlog.get_logger(__name__)

CLEANUP_BATCH = 100


async def delete_abandoned_uploads(uow: UnitOfWork) -> None:
    while True:
        async with uow:
            found = await uow.images.lock_abandoned(ABANDONED_UPLOAD_AFTER, CLEANUP_BATCH)
            used = await uow.recipes.find_used_images(found)
            await uow.images.reject_uploads(used, "not_uploaded")
            await uow.images.delete([image_id for image_id in found if image_id not in used])
            await uow.commit()
        if found:
            logger.info("images.abandoned", rejected=len(used), deleted=len(found) - len(used))
        if len(found) < CLEANUP_BATCH:
            return


async def delete_detached_images(uow: UnitOfWork, storage: ObjectStorage) -> None:
    await _mark_detached(uow)
    await _delete_marked(uow, storage)


async def _mark_detached(uow: UnitOfWork) -> None:
    while True:
        async with uow:
            found = await uow.images.lock_detached(DETACHED_IMAGE_REST, CLEANUP_BATCH)
            used = await uow.recipes.find_used_images(found)
            await uow.images.mark_deleting([image_id for image_id in found if image_id not in used])
            await uow.commit()
        if len(found) < CLEANUP_BATCH:
            return


async def _delete_marked(uow: UnitOfWork, storage: ObjectStorage) -> None:
    last: UUID | None = None
    while True:
        async with uow:
            marked = await uow.images.list_deleting(last, CLEANUP_BATCH)
            used = await uow.recipes.find_used_images([image.id for image in marked])
        for image_id in used:
            logger.error("image_cleanup_conflict", image_id=str(image_id))
        doomed = [image for image in marked if image.id not in used]
        if doomed:
            await storage.delete(
                [
                    variant_key(image.workspace_id, image.id, size)
                    for image in doomed
                    for size in ImageSize
                ]
            )
            async with uow:
                await uow.images.delete([image.id for image in doomed])
                await uow.commit()
            logger.info("images.detached_deleted", deleted=len(doomed))
        if len(marked) < CLEANUP_BATCH:
            return
        last = marked[-1].id


async def delete_files_of_deleted_workspaces(
    deletions: WorkspaceDeletions, storage: ObjectStorage
) -> None:
    for workspace_id in await deletions.list_unfinished(CLEANUP_BATCH):
        deleted = await storage.delete_folder(workspace_folder(workspace_id))
        await deletions.finish(workspace_id)
        logger.info(
            "images.workspace_files_deleted", workspace_id=str(workspace_id), deleted=deleted
        )


async def reconcile_storage(deletions: WorkspaceDeletions, storage: ObjectStorage) -> None:
    for workspace_id in await deletions.list_finished():
        late = await storage.delete_folder(workspace_folder(workspace_id))
        if late:
            logger.warning(
                "images.late_files_deleted", workspace_id=str(workspace_id), deleted=late
            )
    await deletions.purge()
    await _report_orphans(deletions, storage)


async def _report_orphans(deletions: WorkspaceDeletions, storage: ObjectStorage) -> None:
    names = await storage.list_folders(IMAGES_FOLDER)
    workspaces = {name: workspace_id for name in names if (workspace_id := _as_uuid(name))}
    unknown = await deletions.find_unknown(set(workspaces.values()))
    for name in names:
        if name in workspaces and workspaces[name] not in unknown:
            continue
        prefix = f"{IMAGES_FOLDER}{name}/"
        if await storage.has_files(prefix):
            logger.error("image_orphan_prefix", prefix=prefix)


def _as_uuid(name: str) -> UUID | None:
    try:
        return UUID(name)
    except ValueError:
        return None
