from uuid import UUID

from app.core.exceptions import QuotaExceededError
from app.core.text import search_key
from app.modules.catalog.domain.exceptions import TagExistsError, TagNotFoundError
from app.modules.catalog.domain.quotas import TAGS_PER_WORKSPACE
from app.modules.catalog.domain.tags import normalize_tag_name
from app.modules.catalog.service.dto import TagDTO, TagUsageDTO
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.catalog.service.workspace_lock import lock_workspace
from app.modules.identity.service.dto import WorkspaceAccessDTO


async def create_tag(
    access: WorkspaceAccessDTO,
    name: str,
    uow: UnitOfWork,
    audit: AuditEvents,
    quota: int = TAGS_PER_WORKSPACE,
) -> TagDTO:
    name = normalize_tag_name(name)
    key = search_key(name)
    async with uow:
        await lock_workspace(access, uow)
        existing = await uow.tags.find_by_key(access.workspace_id, key)
        if existing is not None:
            raise TagExistsError(existing)
        if await uow.tags.count(access.workspace_id) >= quota:
            raise QuotaExceededError("tags", quota)
        tag = await uow.tags.create(access.workspace_id, access.user_id, name, key)
        await uow.commit()
    audit.tag_created(access.workspace_id, access.user_id, tag.id)
    return tag


async def list_tags(
    access: WorkspaceAccessDTO,
    uow: UnitOfWork,
    quota: int = TAGS_PER_WORKSPACE,
) -> list[TagUsageDTO]:
    async with uow:
        tags = await uow.tags.list_all(access.workspace_id, limit=quota + 1)
    return tags


async def rename_tag(
    access: WorkspaceAccessDTO, tag_id: UUID, name: str, uow: UnitOfWork, audit: AuditEvents
) -> TagDTO:
    name = normalize_tag_name(name)
    async with uow:
        await lock_workspace(access, uow)
        existing = await uow.tags.get(access.workspace_id, tag_id)
        if existing is None:
            raise TagNotFoundError()
        if existing.name == name:
            return existing
        key = search_key(name)
        existing_id = await uow.tags.find_by_key(access.workspace_id, key)
        if key != search_key(existing.name) and existing_id is not None:
            raise TagExistsError(existing_id)
        renamed = await uow.tags.rename(tag_id, name, key)
        await uow.commit()
    audit.tag_renamed(access.workspace_id, access.user_id, tag_id)
    return renamed


async def delete_tag(
    access: WorkspaceAccessDTO, tag_id: UUID, uow: UnitOfWork, audit: AuditEvents
) -> None:
    async with uow:
        await lock_workspace(access, uow)
        if not await uow.tags.delete(access.workspace_id, tag_id):
            raise TagNotFoundError()
        await uow.commit()
    audit.tag_deleted(access.workspace_id, access.user_id, tag_id)
