import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from pydantic import SecretStr

from app.modules.catalog.infrastructure.s3_url_signer import S3ImageUrls, presign_get

WORKSPACE_ID, IMAGE_ID = uuid.uuid7(), uuid.uuid7()


def test_signature_is_the_one_from_the_aws_documentation() -> None:
    url = presign_get(
        origin="https://examplebucket.s3.amazonaws.com",
        path="/test.txt",
        region="us-east-1",
        access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        signed_at=datetime(2013, 5, 24, tzinfo=UTC),
        expires=timedelta(days=1),
    )

    assert url == (
        "https://examplebucket.s3.amazonaws.com/test.txt?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        "&X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20130524%2Fus-east-1%2Fs3%2Faws4_request"
        "&X-Amz-Date=20130524T000000Z&X-Amz-Expires=86400&X-Amz-SignedHeaders=host"
        "&X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"
    )


def _urls(now: datetime) -> S3ImageUrls:
    return S3ImageUrls(
        origin="https://files.recipes.ru",
        region="us-east-1",
        bucket="recipes",
        access_key="access",
        secret_key=SecretStr("secret"),
        now=lambda: now,
    )


def test_addresses_are_the_same_all_day_and_new_the_next_day() -> None:
    morning = _urls(datetime(2026, 12, 29, 0, 0, 1, tzinfo=UTC)).for_image(WORKSPACE_ID, IMAGE_ID)
    night = _urls(datetime(2026, 12, 29, 23, 59, 59, 9, tzinfo=UTC)).for_image(
        WORKSPACE_ID, IMAGE_ID
    )
    tomorrow = _urls(datetime(2026, 12, 30, tzinfo=UTC)).for_image(WORKSPACE_ID, IMAGE_ID)

    assert morning == night
    assert morning.small != tomorrow.small


def test_address_leads_to_the_public_storage_until_the_end_of_tomorrow() -> None:
    urls = _urls(datetime(2026, 12, 29, 15, tzinfo=UTC)).for_image(WORKSPACE_ID, IMAGE_ID)
    small, large = urlsplit(urls.small), urlsplit(urls.large)

    assert (small.scheme, small.netloc) == ("https", "files.recipes.ru")
    assert small.path == f"/recipes/images/{WORKSPACE_ID}/{IMAGE_ID}/400.webp"
    assert large.path == f"/recipes/images/{WORKSPACE_ID}/{IMAGE_ID}/1280.webp"
    query = parse_qs(small.query)
    assert query["X-Amz-Date"] == ["20261229T000000Z"]
    assert query["X-Amz-Expires"] == ["172800"]
    assert "secret" not in urls.small
