from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.catalog.domain.enums import ImageStatus


class RequestUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    declared_bytes: int = Field(..., description="Exact size of the file, up to 50 MB")


class UploadTicketResponse(BaseModel):
    method: str = Field(..., description="HTTP method of the upload")
    url: str = Field(..., description="Signed address for one file of the declared size")
    headers: dict[str, str] = Field(..., description="Headers to send with the file")


class RequestUploadResponse(BaseModel):
    id: UUID = Field(..., description="Unique image identifier")
    upload: UploadTicketResponse = Field(..., description="How to upload the file; ten minutes")


class ImageStatusResponse(BaseModel):
    id: UUID = Field(..., description="Unique image identifier")
    status: ImageStatus = Field(..., description="Where the image is on its way to being shown")


class ImageUrlsResponse(BaseModel):
    small: str = Field(..., description="Signed address of a WebP up to 400 pixels")
    large: str = Field(..., description="Signed address of a WebP up to 1280 pixels")


class ImageResponse(ImageStatusResponse):
    width: int | None = Field(..., description="Width of the large file; null until ready")
    height: int | None = Field(..., description="Height of the large file; null until ready")
    urls: ImageUrlsResponse | None = Field(
        ..., description="The same all day long, valid until the end of tomorrow; null until ready"
    )


class ImageCardResponse(ImageStatusResponse):
    url: str | None = Field(..., description="Signed address of the small WebP; null until ready")
