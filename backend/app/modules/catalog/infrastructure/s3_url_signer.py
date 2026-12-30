import hashlib
import hmac
from collections.abc import Callable
from datetime import datetime, timedelta
from urllib.parse import quote, urlsplit
from uuid import UUID

from pydantic import SecretStr

from app.modules.catalog.domain.enums import ImageSize
from app.modules.catalog.domain.images import IMAGE_URL_TTL, variant_key
from app.modules.catalog.service.dto import ImageUrlsDTO

ALGORITHM = "AWS4-HMAC-SHA256"


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def presign_get(
    *,
    origin: str,
    path: str,
    region: str,
    access_key: str,
    secret_key: str,
    signed_at: datetime,
    expires: timedelta,
) -> str:
    day, moment = signed_at.strftime("%Y%m%d"), signed_at.strftime("%Y%m%dT%H%M%SZ")
    scope = f"{day}/{region}/s3/aws4_request"
    parameters = {
        "X-Amz-Algorithm": ALGORITHM,
        "X-Amz-Credential": f"{access_key}/{scope}",
        "X-Amz-Date": moment,
        "X-Amz-Expires": str(int(expires.total_seconds())),
        "X-Amz-SignedHeaders": "host",
    }
    query = "&".join(f"{name}={quote(value, safe='')}" for name, value in parameters.items())
    encoded_path = quote(path)
    request = "\n".join(
        (
            "GET",
            encoded_path,
            query,
            f"host:{urlsplit(origin).netloc}",
            "",
            "host",
            "UNSIGNED-PAYLOAD",
        )
    )
    message = "\n".join([ALGORITHM, moment, scope, hashlib.sha256(request.encode()).hexdigest()])
    key = f"AWS4{secret_key}".encode()
    for part in (day, region, "s3", "aws4_request"):
        key = _hmac(key, part)
    return f"{origin}{encoded_path}?{query}&X-Amz-Signature={_hmac(key, message).hex()}"


class S3ImageUrls:
    def __init__(
        self,
        origin: str,
        region: str,
        bucket: str,
        access_key: str,
        secret_key: SecretStr,
        now: Callable[[], datetime],
    ):
        self._origin = origin
        self._region = region
        self._bucket = bucket
        self._access_key = access_key
        self._secret_key = secret_key
        self._now = now

    def for_image(self, workspace_id: UUID, image_id: UUID) -> ImageUrlsDTO:
        today = self._now().replace(hour=0, minute=0, second=0, microsecond=0)

        def sign(size: ImageSize) -> str:
            return presign_get(
                origin=self._origin,
                path=f"/{self._bucket}/{variant_key(workspace_id, image_id, size)}",
                region=self._region,
                access_key=self._access_key,
                secret_key=self._secret_key.get_secret_value(),
                signed_at=today,
                expires=IMAGE_URL_TTL,
            )

        return ImageUrlsDTO(small=sign(ImageSize.SMALL), large=sign(ImageSize.LARGE))
