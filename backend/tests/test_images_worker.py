import asyncio
import os
import signal
import sys
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from libvips import require_libvips
from metrics_probe import free_port, scrape_until
from pydantic import SecretStr
from seaweed import BUCKET, WORKER_ACCESS_KEY, WORKER_SECRET_KEY, open_worker_client
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import ImageWorkerSection, StorageSection, get_settings
from app.core.db import dispose_engine, get_engine, get_session_factory
from app.modules.catalog.domain.enums import ImageStatus
from app.modules.catalog.domain.images import upload_key
from app.modules.catalog.infrastructure.models import Image
from app.modules.identity.infrastructure.models import DeletedWorkspace, Workspace
from app.workers import images
from app.workers.images import _check_lease

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

BACKEND = Path(__file__).resolve().parents[1]
PHOTO = Path(__file__).with_name("photos") / "rotated_with_gps.heic"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"/>'

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def factory(migrated_schema: None, _point_redis_at_container: None) -> AsyncIterator[Factory]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    yield async_sessionmaker(get_engine(), expire_on_commit=False)

    async with get_engine().begin() as connection:
        await connection.execute(text("DELETE FROM workspaces"))
    await dispose_engine()


@pytest.fixture
async def storage(storage_url: str) -> AsyncIterator[S3Client]:
    async with open_worker_client(storage_url) as opened:
        yield opened


async def _spawn(storage_url: str, **env: str) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.workers.images",
        cwd=BACKEND,
        env={
            **os.environ,
            "STORAGE__ENDPOINT_URL": storage_url,
            "STORAGE__WORKER_ACCESS_KEY": WORKER_ACCESS_KEY,
            "STORAGE__WORKER_SECRET_KEY": WORKER_SECRET_KEY,
            "IMAGE_WORKER__POLL_INTERVAL_SECONDS": "0.2",
            **env,
        },
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )


async def _until_started(process: asyncio.subprocess.Process) -> None:
    assert process.stdout is not None
    async with asyncio.timeout(15):
        while b"images.started" not in (line := await process.stdout.readline()):
            assert line, "the worker has stopped before it started"


async def _finish(
    process: asyncio.subprocess.Process, sig: int | None = None
) -> tuple[int | None, str]:
    if sig is not None:
        process.send_signal(sig)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=15)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return process.returncode, output.decode()


async def _queue(
    factory: Factory, storage: S3Client, content: bytes
) -> tuple[uuid.UUID, uuid.UUID]:
    async with factory() as session:
        workspace = Workspace(name="Дом")
        session.add(workspace)
        await session.flush()
        image = Image(workspace_id=workspace.id, declared_bytes=len(content))
        session.add(image)
        await session.flush()
        key = upload_key(workspace.id, image.id)
        await storage.put_object(Bucket=BUCKET, Key=key, Body=content)
        image.status = ImageStatus.PENDING
        await session.commit()
    return workspace.id, image.id


async def _until_done(factory: Factory, image_id: uuid.UUID, seconds: float = 15) -> Any:
    deadline = time.monotonic() + seconds
    while True:
        async with factory() as session:
            row = (
                await session.execute(
                    select(
                        Image.status,
                        Image.last_error,
                        Image.width,
                        Image.height,
                        Image.stored_bytes,
                    ).where(Image.id == image_id)
                )
            ).one()
        if row.status is not ImageStatus.PENDING or time.monotonic() > deadline:
            return row
        await asyncio.sleep(0.1)


async def _keys(storage: S3Client, prefix: str) -> dict[str, int]:
    listed = await storage.list_objects_v2(Bucket=BUCKET, Prefix=prefix)
    return {item["Key"].removeprefix(prefix): item["Size"] for item in listed.get("Contents", [])}


async def test_worker_makes_a_photo_ready_after_refusing_a_bad_one(
    factory: Factory, storage: S3Client, storage_url: str
) -> None:
    require_libvips()
    _, bad = await _queue(factory, storage, SVG)
    workspace_id, good = await _queue(factory, storage, PHOTO.read_bytes())
    process = await _spawn(storage_url)

    refused, ready = await _until_done(factory, bad), await _until_done(factory, good)
    code, output = await _finish(process, signal.SIGTERM)

    assert (refused.status, refused.last_error) == (ImageStatus.FAILED, "unsupported_format")
    assert (ready.status, ready.width, ready.height) == (ImageStatus.READY, 240, 320), output
    files = await _keys(storage, f"images/{workspace_id}/{good}/")
    assert set(files) == {"400.webp", "1280.webp"}
    assert sum(files.values()) == ready.stored_bytes
    assert await _keys(storage, f"uploads/{workspace_id}/") == {}
    assert code == 0
    assert "images.started" in output
    assert "images.stopped" in output
    assert "Traceback" not in output
    assert "SecretPhone" not in output
    assert WORKER_SECRET_KEY not in output


async def test_worker_cleans_up_on_its_own(
    factory: Factory, storage: S3Client, storage_url: str
) -> None:
    deleted = uuid.uuid7()
    old = text("now() - interval '2 days'")
    async with factory() as session:
        workspace = Workspace(name="Дом")
        session.add_all([workspace, DeletedWorkspace(workspace_id=deleted)])
        await session.flush()
        for status in (ImageStatus.AWAITING_UPLOAD, ImageStatus.READY):
            session.add(
                Image(
                    workspace_id=workspace.id,
                    declared_bytes=1,
                    status=status,
                    created_at=old,
                    updated_at=old,
                )
            )
        await session.commit()
    await storage.put_object(Bucket=BUCKET, Key=f"images/{deleted}/a/400.webp", Body=b"x")
    orphan = f"images/{uuid.uuid7()}/"
    await storage.put_object(Bucket=BUCKET, Key=f"{orphan}a/400.webp", Body=b"x")
    process = await _spawn(storage_url)
    await _until_started(process)
    await asyncio.sleep(4)

    code, output = await _finish(process, signal.SIGTERM)

    async with factory() as session:
        images = await session.scalar(select(func.count()).select_from(Image))
        finished = await session.scalar(select(DeletedWorkspace.files_deleted_at))
        await session.execute(text("DELETE FROM deleted_workspaces"))
        await session.commit()
    await storage.delete_object(Bucket=BUCKET, Key=f"{orphan}a/400.webp")
    assert code == 0, output
    assert images == 0, output
    assert finished is not None
    assert await _keys(storage, f"images/{deleted}/") == {}
    reported = [line for line in output.splitlines() if "image_orphan_prefix" in line]
    assert len([line for line in reported if orphan in line]) == 1


async def test_worker_serves_metrics_while_it_runs(factory: Factory, storage_url: str) -> None:
    metrics_port = free_port()
    process = await _spawn(
        storage_url, METRICS__ENABLED="true", METRICS__IMAGES_PORT=str(metrics_port)
    )

    body = await scrape_until(metrics_port, 'queue_pending{queue="images"}')
    code, output = await _finish(process, signal.SIGTERM)

    assert "db_pool_connections_max 15.0" in body
    assert 'worker_heartbeat_timestamp_seconds{worker="images"}' in body
    assert code == 0, output
    assert "Traceback" not in output


async def test_idle_worker_stops_at_once_on_sigterm(factory: Factory, storage_url: str) -> None:
    process = await _spawn(storage_url, IMAGE_WORKER__POLL_INTERVAL_SECONDS="30")
    await _until_started(process)
    started = time.monotonic()

    code, output = await _finish(process, signal.SIGTERM)

    assert code == 0, output
    assert time.monotonic() - started < 3
    assert "images.stopped" in output


async def test_unavailable_storage_postpones_the_image(
    factory: Factory, storage: S3Client, storage_url: str
) -> None:
    _, image_id = await _queue(factory, storage, SVG)
    process = await _spawn("http://127.0.0.1:1")
    await _until_started(process)
    await asyncio.sleep(3)

    code, _ = await _finish(process, signal.SIGTERM)
    postponed = await _until_done(factory, image_id, seconds=0)

    assert code == 0
    assert (postponed.status, postponed.last_error) == (ImageStatus.PENDING, "storage_unavailable")


async def test_worker_survives_an_unreachable_database(factory: Factory, storage_url: str) -> None:
    process = await _spawn(storage_url, DB__PORT="1")
    await _until_started(process)
    await asyncio.sleep(3)
    alive = process.returncode is None

    code, output = await _finish(process, signal.SIGTERM)

    assert alive
    assert output.count("images.batch_failed") >= 2
    assert code == 0


async def test_worker_refuses_to_start_with_a_short_lease(
    factory: Factory, storage_url: str
) -> None:
    code, output = await _finish(await _spawn(storage_url, IMAGE_WORKER__LEASE_SECONDS="100"))

    assert code == 1
    assert "IMAGE_WORKER__LEASE_SECONDS" in output


async def test_worker_refuses_to_start_without_its_own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    storage = settings.storage.model_copy(
        update={
            "api_access_key": "api",
            "api_secret_key": SecretStr("api-secret"),
            "worker_secret_key": None,
        }
    )
    monkeypatch.setattr(
        images, "get_settings", lambda: settings.model_copy(update={"storage": storage})
    )
    monkeypatch.setattr(images, "forbid_process_inspection", lambda: None)
    monkeypatch.setattr(images, "configure_logging", lambda: None)

    with pytest.raises(ValueError, match="STORAGE__WORKER_SECRET_KEY"):
        async with asyncio.timeout(5):
            await images.run()


def test_default_lease_is_longer_than_the_slowest_image() -> None:
    _check_lease(ImageWorkerSection(), StorageSection())


@pytest.mark.parametrize("worker", [{"batch_size": 2}, {"lease_seconds": 162}])
def test_lease_shorter_than_the_slowest_batch_is_refused(worker: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="IMAGE_WORKER__LEASE_SECONDS"):
        _check_lease(ImageWorkerSection.model_validate(worker), StorageSection())
