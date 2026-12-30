from dataclasses import replace
from uuid import UUID

from app.modules.catalog.domain.enums import ImageStatus
from app.modules.catalog.service.dto import ImageDTO
from app.modules.catalog.service.ports.image_urls import ImageUrls


def with_urls(image: ImageDTO, workspace_id: UUID, urls: ImageUrls) -> ImageDTO:
    if image.status is not ImageStatus.READY:
        return image
    return replace(image, urls=urls.for_image(workspace_id, image.id))
