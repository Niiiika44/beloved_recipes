import uuid
from collections.abc import AsyncIterator, Iterator
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from catalog_cook import Cook, new_cook
from fastapi import FastAPI
from pydantic import SecretStr
from seaweed import ACCESS_KEY, BUCKET, SECRET_KEY, open_api_client, open_worker_client
from sqlalchemy import delete, select, update

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.modules.catalog.domain.enums import ImageSize, ImageStatus
from app.modules.catalog.domain.images import variant_key
from app.modules.catalog.infrastructure.models import Image

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

IMAGES = "/api/v1/workspaces/{workspace_id}/images"
FILE = b"x" * 1024


def _path(cook: Cook) -> str:
    return IMAGES.format(workspace_id=cook.workspace_id)


@pytest.fixture
async def storage(app: FastAPI, storage_url: str) -> AsyncIterator[S3Client]:
    async with open_api_client(storage_url) as opened:
        app.state.storage_client = opened
        app.state.storage_signing_client = opened
        yield opened


@pytest.fixture
async def cook(client: httpx.AsyncClient, storage: S3Client) -> Cook:
    return await new_cook(client, "cook")


async def _request(cook: Cook, size: int = len(FILE), key: str | None = None) -> Any:
    response = await cook.send("POST", _path(cook), {"declared_bytes": size}, key)
    assert response.status_code == 201
    return response.json()


async def _upload(upload: dict[str, Any], content: bytes = FILE) -> int:
    async with httpx.AsyncClient() as http:
        response = await http.request(
            upload["method"], upload["url"], content=content, headers=upload["headers"]
        )
    return response.status_code


async def _statuses() -> list[ImageStatus]:
    async with get_session_factory()() as session:
        return list(await session.scalars(select(Image.status).order_by(Image.id)))


async def test_requested_upload_goes_straight_to_the_storage(cook: Cook, storage: S3Client) -> None:
    response = await cook.send("POST", _path(cook), {"declared_bytes": len(FILE)})
    body = response.json()

    assert response.status_code == 201
    assert response.headers["location"] == f"{_path(cook)}/{body['id']}"
    assert response.headers["cache-control"] == "no-store"
    assert set(body) == {"id", "upload"}
    assert (body["upload"]["method"], body["upload"]["headers"]) == ("PUT", {})
    assert await _upload(body["upload"]) == 200
    key = f"uploads/{cook.workspace_id}/{body['id']}"
    assert (await storage.head_object(Bucket=BUCKET, Key=key))["ContentLength"] == len(FILE)


async def test_file_of_another_size_is_not_taken(cook: Cook) -> None:
    requested = await _request(cook)

    assert await _upload(requested["upload"], FILE + b"x") == 403
    assert await _upload(requested["upload"], FILE[1:]) == 403


async def test_image_goes_from_a_request_to_the_queue(cook: Cook) -> None:
    requested = await _request(cook)
    one = f"{_path(cook)}/{requested['id']}"

    early = await cook.send("POST", f"{one}/complete")
    waiting = await cook.send("GET", one)
    await _upload(requested["upload"])
    completed = await cook.send("POST", f"{one}/complete")
    again = await cook.send("POST", f"{one}/complete")
    queued = await cook.send("GET", one)

    assert (early.status_code, early.json()["type"]) == (409, "/problems/image-not-uploaded")
    unknown = {"width": None, "height": None, "urls": None}
    assert waiting.json() == {"id": requested["id"], "status": "awaiting_upload", **unknown}
    assert (completed.status_code, again.status_code, queued.status_code) == (202, 202, 200)
    for response in (completed, again):
        assert response.json() == {"id": requested["id"], "status": "pending"}
    assert queued.json() == {"id": requested["id"], "status": "pending", **unknown}


async def test_retried_request_makes_one_image_and_repeats_its_ticket(cook: Cook) -> None:
    first = await _request(cook, key="photo-1")
    second = await _request(cook, key="photo-1")

    assert first == second
    assert len(await _statuses()) == 1


async def test_retried_completion_is_the_same_answer(cook: Cook) -> None:
    requested = await _request(cook)
    await _upload(requested["upload"])
    path = f"{_path(cook)}/{requested['id']}/complete"

    first = await cook.send("POST", path, key="done-1")
    second = await cook.send("POST", path, key="done-1")

    assert (first.status_code, first.json()) == (second.status_code, second.json())
    assert second.headers["idempotent-replayed"] == "true"


@pytest.mark.parametrize(
    ("size", "reason"), [(0, "not_positive"), (50 * 1024 * 1024 + 1, "too_large")]
)
async def test_bad_size_points_at_the_size(cook: Cook, size: int, reason: str) -> None:
    response = await cook.send("POST", _path(cook), {"declared_bytes": size})

    assert response.status_code == 422
    assert response.json()["type"] == "/problems/upload-size-invalid"
    assert response.json()["errors"][0]["loc"] == ["body", "declared_bytes"]
    assert response.json()["errors"][0]["type"] == reason


async def test_hundred_and_first_upload_of_the_day_is_refused(cook: Cook) -> None:
    for _ in range(100):
        await _request(cook)

    refused = await cook.send("POST", _path(cook), {"declared_bytes": 1})

    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) > 80_000
    assert len(await _statuses()) == 100


async def test_full_workspace_takes_no_more_images(cook: Cook) -> None:
    async with get_session_factory()() as session:
        session.add_all(
            [Image(workspace_id=cook.workspace_id, declared_bytes=1) for _ in range(512)]
        )
        await session.commit()

    refused = await cook.send("POST", _path(cook), {"declared_bytes": 1})

    assert refused.status_code == 409
    assert refused.json()["type"] == "/problems/quota-exceeded"
    assert refused.json()["quota"] == "image_bytes"


async def test_image_of_another_workspace_is_like_a_missing_one(
    client: httpx.AsyncClient, cook: Cook
) -> None:
    stranger = await new_cook(client, "stranger")
    theirs = (await _request(stranger))["id"]

    for image_id in (theirs, uuid.uuid7()):
        for method, tail in (("GET", ""), ("POST", "/complete")):
            response = await cook.send(method, f"{_path(cook)}/{image_id}{tail}")
            assert response.status_code == 404
            assert response.json()["type"] == "/problems/image-not-found"
    outside = await cook.send("GET", f"{_path(stranger)}/{theirs}")
    assert outside.json()["type"] == "/problems/workspace-not-found"


async def test_failed_image_cannot_be_completed(cook: Cook) -> None:
    requested = await _request(cook)
    async with get_session_factory()() as session:
        await session.execute(update(Image).values(status=ImageStatus.FAILED))
        await session.commit()

    refused = await cook.send("POST", f"{_path(cook)}/{requested['id']}/complete")

    assert refused.status_code == 409
    assert refused.json()["type"] == "/problems/image-not-uploadable"


async def test_dead_storage_is_a_503_and_the_image_still_waits(app: FastAPI, cook: Cook) -> None:
    requested = await _request(cook)
    async with open_api_client("http://127.0.0.1:1") as dead:
        app.state.storage_client = dead
        response = await cook.send("POST", f"{_path(cook)}/{requested['id']}/complete")

    assert response.status_code == 503
    assert await _statuses() == [ImageStatus.AWAITING_UPLOAD]


async def test_image_removed_before_completion_is_not_found(cook: Cook) -> None:
    requested = await _request(cook)
    async with get_session_factory()() as session:
        await session.execute(delete(Image))
        await session.commit()

    response = await cook.send("POST", f"{_path(cook)}/{requested['id']}/complete")

    assert response.status_code == 404


@pytest.fixture
def _real_keys(app: FastAPI, storage_url: str) -> Iterator[None]:
    settings = get_settings()
    storage = settings.storage.model_copy(
        update={
            "public_endpoint_url": storage_url,
            "api_access_key": ACCESS_KEY,
            "api_secret_key": SecretStr(SECRET_KEY),
        }
    )
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(
        update={"storage": storage}
    )

    yield

    del app.dependency_overrides[get_settings]


async def _ready(cook: Cook, storage_url: str) -> str:
    image_id: str = (await _request(cook))["id"]
    async with open_worker_client(storage_url) as worker:
        for size in ImageSize:
            await worker.put_object(
                Bucket=BUCKET,
                Key=variant_key(cook.workspace_id, uuid.UUID(image_id), size),
                Body=size.value.encode(),
            )
    async with get_session_factory()() as session:
        await session.execute(
            update(Image)
            .where(Image.id == uuid.UUID(image_id))
            .values(status=ImageStatus.READY, width=1280, height=960, stored_bytes=7)
        )
        await session.commit()
    return image_id


@pytest.mark.usefixtures("_real_keys")
async def test_ready_image_opens_by_its_signed_addresses(cook: Cook, storage_url: str) -> None:
    image_id = await _ready(cook, storage_url)

    shown = (await cook.send("GET", f"{_path(cook)}/{image_id}")).json()

    assert (shown["status"], shown["width"], shown["height"]) == ("ready", 1280, 960)
    async with httpx.AsyncClient() as http:
        small, large = (
            await http.get(shown["urls"]["small"]),
            await http.get(shown["urls"]["large"]),
        )
        unsigned = await http.get(shown["urls"]["small"].partition("?")[0])
        other = await http.get(shown["urls"]["small"].replace("400.webp", "1280.webp"))
    assert (small.status_code, small.content) == (200, b"400")
    assert (large.status_code, large.content) == (200, b"1280")
    assert (unsigned.status_code, other.status_code) == (403, 403)


@pytest.mark.usefixtures("_real_keys")
async def test_recipe_shows_its_image_from_the_upload_to_the_end(
    cook: Cook, storage_url: str
) -> None:
    waiting, ready = (await _request(cook))["id"], await _ready(cook, storage_url)
    recipes = _path(cook).removesuffix("/images") + "/recipes"

    created = await cook.send("POST", recipes, {"title": "Рамен", "image_id": waiting})
    one = f"{recipes}/{created.json()['id']}"
    card = (await cook.send("GET", recipes)).json()["items"][0]["image"]
    edited = await cook.send("PATCH", one, {"image_id": {"old": waiting, "new": ready}})
    shown = (await cook.send("GET", f"{_path(cook)}/{ready}")).json()
    ready_card = (await cook.send("GET", recipes)).json()["items"][0]["image"]
    cleared = await cook.send("PATCH", one, {"image_id": {"old": ready, "new": None}})

    assert created.status_code == 201
    assert (created.json()["image"]["id"], created.json()["image"]["urls"]) == (waiting, None)
    assert card == {"id": waiting, "status": "awaiting_upload", "url": None}
    assert edited.json()["image"] == shown
    assert ready_card == {"id": ready, "status": "ready", "url": shown["urls"]["small"]}
    assert cleared.json()["image"] is None


async def test_unusable_image_points_at_the_image(client: httpx.AsyncClient, cook: Cook) -> None:
    stranger = await new_cook(client, "stranger")
    theirs, own = (await _request(stranger))["id"], (await _request(cook))["id"]
    async with get_session_factory()() as session:
        await session.execute(
            update(Image).where(Image.id == uuid.UUID(own)).values(status=ImageStatus.FAILED)
        )
        await session.commit()
    recipes = _path(cook).removesuffix("/images") + "/recipes"
    saved = await cook.send("POST", recipes, {"title": "Борщ"})

    for image_id in (theirs, own, str(uuid.uuid7())):
        created = await cook.send("POST", recipes, {"title": "Рамен", "image_id": image_id})
        edited = await cook.send(
            "PATCH",
            f"{recipes}/{saved.json()['id']}",
            {"image_id": {"old": None, "new": image_id}},
        )
        for response in (created, edited):
            assert response.status_code == 422
            assert response.json()["type"] == "/problems/unknown-image"
            assert response.json()["errors"][0]["loc"] == ["body", "image_id"]


async def test_stale_image_change_is_a_conflict(cook: Cook) -> None:
    first, second = (await _request(cook))["id"], (await _request(cook))["id"]
    recipes = _path(cook).removesuffix("/images") + "/recipes"
    created = await cook.send("POST", recipes, {"title": "Рамен", "image_id": first})

    refused = await cook.send(
        "PATCH",
        f"{recipes}/{created.json()['id']}",
        {"image_id": {"old": None, "new": second}},
    )

    assert refused.status_code == 409
    assert refused.json()["fields"] == ["image_id"]
