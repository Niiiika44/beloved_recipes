from typing import Protocol
from uuid import UUID

from app.modules.catalog.service.dto import ImageUrlsDTO


class ImageUrls(Protocol):
    def for_image(self, workspace_id: UUID, image_id: UUID) -> ImageUrlsDTO: ...
