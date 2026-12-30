from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status

from app.api.idempotency import with_idempotency
from app.api.paths import API_V1_PREFIX, WORKSPACES_PATH
from app.modules.catalog.routes.dependencies import (
    get_audit_events,
    get_idempotent_uow,
    get_image_urls,
    get_object_storage,
    get_rate_limiter,
    get_uow,
)
from app.modules.catalog.routes.schemas.images import (
    ImageResponse,
    ImageStatusResponse,
    RequestUploadRequest,
    RequestUploadResponse,
    UploadTicketResponse,
)
from app.modules.catalog.service.dto import ImageDTO
from app.modules.catalog.service.images import complete_upload, get_image, request_upload
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.image_urls import ImageUrls
from app.modules.catalog.service.ports.object_storage import ObjectStorage
from app.modules.catalog.service.ports.rate_limiter import RateLimiter
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.routes.dependencies import require_workspace_member
from app.modules.identity.service.dto import WorkspaceAccessDTO

router = APIRouter(
    prefix=WORKSPACES_PATH + "/{workspace_id}/images",
    tags=["images"],
    responses={
        401: {"description": "Missing, expired or invalid session"},
        403: {"description": "Nickname is not set yet"},
        404: {"description": "No such workspace, or the user is not its member"},
        429: {
            "description": "Too many requests from this user or in this workspace; see Retry-After"
        },
        503: {"description": "Session store, rate limiter or file storage is unavailable"},
    },
)


def _status(image: ImageDTO) -> ImageStatusResponse:
    return ImageStatusResponse.model_validate(image, from_attributes=True)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=RequestUploadResponse,
    summary="Ask where to upload an image file",
    responses=with_idempotency(
        {
            201: {"description": "Image is awaiting its file; Location points to it"},
            409: {"description": "Images of the workspace take too much space (quota-exceeded)"},
            422: {
                "description": "Invalid workspace id or request body,"
                " or the size is not from 1 byte to 50 MB (upload-size-invalid)"
            },
            429: {
                "description": "Too many requests from this user or in this workspace,"
                " or too many uploads today; see Retry-After"
            },
        }
    ),
)
async def post_image(
    body: RequestUploadRequest,
    response: Response,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> RequestUploadResponse:
    requested = await request_upload(
        access=access,
        declared_bytes=body.declared_bytes,
        uow=uow,
        limiter=limiter,
        storage=storage,
        audit=audit,
    )
    response.headers["Location"] = (
        f"{API_V1_PREFIX}{WORKSPACES_PATH}/{access.workspace_id}/images/{requested.image_id}"
    )
    return RequestUploadResponse(
        id=requested.image_id,
        upload=UploadTicketResponse.model_validate(requested.ticket, from_attributes=True),
    )


@router.post(
    "/{image_id}/complete",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ImageStatusResponse,
    summary="Tell that the image file is uploaded",
    responses=with_idempotency(
        {
            202: {"description": "Image is queued for processing, or was queued before"},
            404: {
                "description": "No such workspace or image (image-not-found),"
                " or the user is not a member"
            },
            409: {
                "description": "The file is missing or has another size (image-not-uploaded),"
                " or the image is failed or being deleted (image-not-uploadable)"
            },
            422: {"description": "Workspace id or image id is not a UUID"},
        }
    ),
)
async def post_image_complete(
    image_id: UUID,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
) -> ImageStatusResponse:
    return _status(
        await complete_upload(access=access, image_id=image_id, uow=uow, storage=storage)
    )


@router.get(
    "/{image_id}",
    response_model=ImageResponse,
    summary="Check on an image of a workspace",
    responses={
        404: {
            "description": "No such workspace or image (image-not-found),"
            " or the user is not a member"
        },
        422: {"description": "Workspace id or image id is not a UUID"},
    },
)
async def get_one_image(
    image_id: UUID,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    urls: Annotated[ImageUrls, Depends(get_image_urls)],
) -> ImageResponse:
    image = await get_image(access=access, image_id=image_id, uow=uow, urls=urls)
    return ImageResponse.model_validate(image, from_attributes=True)
