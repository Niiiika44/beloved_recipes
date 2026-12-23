from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status

from app.api.idempotency import with_idempotency
from app.api.paths import API_V1_PREFIX, WORKSPACES_PATH
from app.modules.catalog.routes.dependencies import get_audit_events, get_idempotent_uow, get_uow
from app.modules.catalog.routes.schemas.tags import (
    CreateTagRequest,
    RenameTagRequest,
    TagResponse,
    TagsResponse,
    TagUsageResponse,
)
from app.modules.catalog.service.dto import TagDTO, TagUsageDTO
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.catalog.service.tags import create_tag, delete_tag, list_tags, rename_tag
from app.modules.identity.routes.dependencies import require_workspace_member
from app.modules.identity.service.dto import WorkspaceAccessDTO

router = APIRouter(
    prefix=WORKSPACES_PATH + "/{workspace_id}/tags",
    tags=["tags"],
    responses={
        401: {"description": "Missing, expired or invalid session"},
        403: {"description": "Nickname is not set yet"},
        404: {"description": "No such workspace, or the user is not its member"},
        429: {
            "description": "Too many requests from this user or in this workspace; see Retry-After"
        },
        503: {"description": "Session store or rate limiter is unavailable"},
    },
)


def _tag(tag: TagDTO) -> TagResponse:
    return TagResponse.model_validate(tag, from_attributes=True)


def _usage(usage: TagUsageDTO) -> TagUsageResponse:
    return TagUsageResponse(**_tag(usage.tag).model_dump(), recipe_count=usage.recipe_count)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=TagResponse,
    summary="Add a tag to a workspace",
    responses=with_idempotency(
        {
            201: {"description": "Tag is created; Location points to it"},
            409: {
                "description": "There is a tag with this name, see existing_id (tag-exists),"
                " or the workspace has too many tags (quota-exceeded)"
            },
            422: {
                "description": "Invalid workspace id, request body or tag name (tag-name-invalid)"
            },
        }
    ),
)
async def post_tag(
    body: CreateTagRequest,
    response: Response,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> TagResponse:
    created = await create_tag(access=access, name=body.name, uow=uow, audit=audit)
    response.headers["Location"] = (
        f"{API_V1_PREFIX}{WORKSPACES_PATH}/{access.workspace_id}/tags/{created.id}"
    )
    return _tag(created)


@router.get(
    "",
    response_model=TagsResponse,
    summary="List tags of a workspace",
    responses={422: {"description": "Workspace id is not a UUID"}},
)
async def get_tags(
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> TagsResponse:
    tags = await list_tags(access=access, uow=uow)
    return TagsResponse(items=[_usage(tag) for tag in tags])


@router.patch(
    "/{tag_id}",
    response_model=TagResponse,
    summary="Rename a tag of a workspace",
    responses=with_idempotency(
        {
            404: {
                "description": "No such workspace or tag (tag-not-found),"
                " or the user is not a member"
            },
            409: {"description": "There is a tag with this name, see existing_id (tag-exists)"},
            422: {"description": "Invalid ids, request body or tag name (tag-name-invalid)"},
        }
    ),
)
async def patch_tag(
    tag_id: UUID,
    body: RenameTagRequest,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> TagResponse:
    renamed = await rename_tag(access=access, tag_id=tag_id, name=body.name, uow=uow, audit=audit)
    return _tag(renamed)


@router.delete(
    "/{tag_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete a tag of a workspace",
    responses=with_idempotency(
        {
            204: {"description": "Tag is deleted and taken off its recipes"},
            404: {
                "description": "No such workspace or tag (tag-not-found),"
                " or the user is not a member"
            },
            422: {"description": "Workspace id or tag id is not a UUID"},
        }
    ),
)
async def delete_one_tag(
    tag_id: UUID,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> None:
    await delete_tag(access=access, tag_id=tag_id, uow=uow, audit=audit)
