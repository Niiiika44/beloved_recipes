import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.queues import QueueStateDTO
from app.modules.catalog.domain.enums import ImageStatus
from app.modules.catalog.infrastructure.models import Image
from app.modules.catalog.infrastructure.repositories.images import SqlImageRepository
from app.modules.catalog.service.dto import ImageDTO, ImageJobDTO
from app.modules.identity.infrastructure.models import User, Workspace


@pytest.fixture
async def session(migrated_schema: None) -> AsyncIterator[AsyncSession]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    async with get_session_factory()() as opened:
        yield opened
        await opened.rollback()

    await dispose_engine()


async def _workspace(session: AsyncSession) -> uuid.UUID:
    workspace = Workspace(name="Дом")
    session.add(workspace)
    await session.flush()
    return workspace.id


async def _user(session: AsyncSession) -> uuid.UUID:
    user = User(email=f"{uuid.uuid4().hex}@example.com", display_name="Cook")
    session.add(user)
    await session.flush()
    return user.id


async def _image(session: AsyncSession, workspace_id: uuid.UUID, **values: Any) -> uuid.UUID:
    image = Image(workspace_id=workspace_id, declared_bytes=1024, **values)
    session.add(image)
    await session.flush()
    return image.id


async def test_created_image_awaits_its_file(session: AsyncSession) -> None:
    workspace_id, author = await _workspace(session), await _user(session)
    repository = SqlImageRepository(session)

    image_id = await repository.create(workspace_id, author, 4321)

    stored = await session.execute(select(Image.workspace_id, Image.created_by))
    assert tuple(stored.one()) == (workspace_id, author)
    assert await repository.get(workspace_id, image_id) == ImageDTO(
        image_id, ImageStatus.AWAITING_UPLOAD, 4321
    )


async def test_image_is_found_only_in_its_workspace(session: AsyncSession) -> None:
    image_id = await _image(session, await _workspace(session))
    elsewhere = await _workspace(session)
    repository = SqlImageRepository(session)

    assert await repository.get(elsewhere, image_id) is None
    assert not await repository.mark_uploaded(elsewhere, image_id)


async def test_quota_counts_an_estimate_of_waiting_and_the_size_of_stored(
    session: AsyncSession,
) -> None:
    workspace_id = await _workspace(session)
    await _image(session, await _workspace(session))
    sizes = {ImageStatus.READY: 70, ImageStatus.DELETING: 7, ImageStatus.FAILED: 3}
    for status in ImageStatus:
        await _image(session, workspace_id, status=status, stored_bytes=sizes.get(status))
    repository = SqlImageRepository(session)

    assert await repository.used_bytes(workspace_id, 500) == 1077
    assert await repository.used_bytes(uuid.uuid7(), 500) == 0


async def test_only_an_awaiting_image_becomes_pending(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    ids = {status: await _image(session, workspace_id, status=status) for status in ImageStatus}
    await session.execute(
        text("UPDATE images SET updated_at = '2020-01-01T00:00:00Z', available_at = updated_at")
    )
    repository = SqlImageRepository(session)

    marked = {
        status: await repository.mark_uploaded(workspace_id, image_id)
        for status, image_id in ids.items()
    }

    assert marked == {status: status is ImageStatus.AWAITING_UPLOAD for status in ImageStatus}
    rows = await session.execute(select(Image.id, Image.status, Image.updated_at))
    stored = {row.id: (row.status, row.updated_at.year > 2020) for row in rows}
    assert stored[ids[ImageStatus.AWAITING_UPLOAD]] == (ImageStatus.PENDING, True)
    assert stored[ids[ImageStatus.FAILED]] == (ImageStatus.FAILED, False)


async def test_queue_goes_by_the_time_of_upload_and_not_of_request(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    old = await _image(
        session, workspace_id, available_at=text("'2020-01-01T00:00:00Z'::timestamptz")
    )

    await SqlImageRepository(session).mark_uploaded(workspace_id, old)

    assert await session.scalar(select(Image.available_at == func.now())) is True


LEASE = timedelta(minutes=3)


def _ago(minutes: int) -> Any:
    return func.now() - timedelta(minutes=minutes)


def _ahead(minutes: int) -> Any:
    return func.now() + timedelta(minutes=minutes)


async def _pending(session: AsyncSession, **values: Any) -> uuid.UUID:
    return await _image(
        session, await _workspace(session), **{"status": ImageStatus.PENDING, **values}
    )


async def test_claim_leases_the_oldest_image_and_counts_the_attempt(session: AsyncSession) -> None:
    await _pending(session, available_at=_ago(1))
    oldest = await _pending(session, available_at=_ago(5))

    [job] = await SqlImageRepository(session).claim(1, LEASE)

    row = (
        await session.execute(
            select(Image.workspace_id, Image.locked_until == func.now() + LEASE).where(
                Image.id == oldest
            )
        )
    ).one()
    assert job == ImageJobDTO(id=oldest, workspace_id=row[0], attempts=1)
    assert row[1] is True


@pytest.mark.parametrize(
    "values",
    [
        {"status": ImageStatus.AWAITING_UPLOAD},
        {"status": ImageStatus.READY},
        {"status": ImageStatus.FAILED},
        {"status": ImageStatus.DELETING},
        {"available_at": _ahead(10)},
        {"locked_until": _ahead(1)},
    ],
    ids=["awaiting", "ready", "failed", "deleting", "postponed", "leased"],
)
async def test_claim_skips_images_that_are_not_due(
    session: AsyncSession, values: dict[str, Any]
) -> None:
    await _pending(session, **values)

    assert await SqlImageRepository(session).claim(10, LEASE) == []


async def test_claim_takes_an_image_whose_lease_expired(session: AsyncSession) -> None:
    image_id = await _pending(session, locked_until=_ago(1), attempts=1)

    [job] = await SqlImageRepository(session).claim(10, LEASE)

    assert (job.id, job.attempts) == (image_id, 2)


async def test_simultaneous_claims_share_nothing_and_do_not_wait(migrated_schema: None) -> None:
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    factory = get_session_factory()
    async with factory() as session:
        ids = {await _pending(session) for _ in range(2)}
        await session.commit()
    try:
        async with factory() as first, factory() as second, factory() as third:
            await second.execute(text("SET LOCAL lock_timeout = '1s'"))
            taken = [
                await SqlImageRepository(opened).claim(1, LEASE)
                for opened in (first, second, third)
            ]
        assert [len(jobs) for jobs in taken] == [1, 1, 0]
        assert {jobs[0].id for jobs in taken[:2]} == ids
    finally:
        async with factory() as session:
            await session.execute(text("DELETE FROM workspaces"))
            await session.commit()
        await dispose_engine()


async def test_claim_uses_the_partial_index_in_a_generic_plan(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    await session.execute(
        text(
            "INSERT INTO images (id, workspace_id, status, declared_bytes)"
            " SELECT gen_random_uuid(), :workspace, 'ready', 1 FROM generate_series(1, 5000)"
        ),
        {"workspace": workspace_id},
    )
    await session.execute(text("ANALYZE images"))
    await session.execute(text("SET LOCAL plan_cache_mode = force_generic_plan"))
    await SqlImageRepository(session).claim(1, LEASE)

    scans = await session.execute(
        text(
            "SELECT pg_stat_get_xact_numscans('images_available_at_pending_idx'::regclass),"
            " pg_stat_get_xact_numscans('images'::regclass)"
        )
    )

    assert tuple(scans.one()) == (1, 0)


async def _state(session: AsyncSession, image_id: uuid.UUID) -> tuple[Any, ...]:
    row = await session.execute(
        select(
            Image.status,
            Image.stored_bytes,
            Image.width,
            Image.height,
            Image.locked_until,
            Image.last_error,
        ).where(Image.id == image_id)
    )
    return tuple(row.one())


async def test_ready_image_keeps_its_size_and_leaves_the_queue(session: AsyncSession) -> None:
    image_id = await _pending(session, locked_until=_ahead(1), last_error="unexpected")
    repository = SqlImageRepository(session)

    assert await repository.mark_ready(image_id, 777, 1280, 960)

    assert await _state(session, image_id) == (ImageStatus.READY, 777, 1280, 960, None, None)
    assert await repository.claim(10, LEASE) == []


async def test_retried_image_waits_for_its_delay(session: AsyncSession) -> None:
    image_id = await _pending(session, locked_until=_ahead(1))

    await SqlImageRepository(session).retry(image_id, timedelta(minutes=2), "storage_unavailable")

    assert await _state(session, image_id) == (
        ImageStatus.PENDING,
        None,
        None,
        None,
        None,
        "storage_unavailable",
    )
    due = await session.scalar(select(Image.available_at == func.now() + timedelta(minutes=2)))
    assert due is True


async def test_failed_image_keeps_its_reason(session: AsyncSession) -> None:
    image_id = await _pending(session, locked_until=_ahead(1))

    await SqlImageRepository(session).fail(image_id, "decode_error")

    assert await _state(session, image_id) == (
        ImageStatus.FAILED,
        None,
        None,
        None,
        None,
        "decode_error",
    )


@pytest.mark.parametrize("status", [ImageStatus.READY, ImageStatus.DELETING, ImageStatus.FAILED])
async def test_late_worker_does_not_touch_a_finished_image(
    session: AsyncSession, status: ImageStatus
) -> None:
    image_id = await _pending(session, status=status, stored_bytes=5)
    before = await _state(session, image_id)
    repository = SqlImageRepository(session)

    assert not await repository.mark_ready(image_id, 1, 1, 1)
    await repository.retry(image_id, timedelta(minutes=1), "late")
    await repository.fail(image_id, "late")

    assert await _state(session, image_id) == before


async def test_only_a_usable_image_of_the_workspace_can_be_attached(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    ids = {status: await _image(session, workspace_id, status=status) for status in ImageStatus}
    repository = SqlImageRepository(session)

    attachable = {
        status
        for status, image_id in ids.items()
        if await repository.lock_attachable(workspace_id, image_id)
    }

    assert attachable == {ImageStatus.AWAITING_UPLOAD, ImageStatus.PENDING, ImageStatus.READY}
    assert not await repository.lock_attachable(uuid.uuid7(), ids[ImageStatus.READY])


async def test_attached_image_can_be_finished_but_not_removed(migrated_schema: None) -> None:
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    factory = get_session_factory()
    async with factory() as session:
        workspace_id = await _workspace(session)
        image_id = await _image(session, workspace_id, status=ImageStatus.PENDING)
        await session.commit()
    try:
        async with factory() as attaching, factory() as other:
            assert await SqlImageRepository(attaching).lock_attachable(workspace_id, image_id)
            await other.execute(text("SET lock_timeout = '1s'"))
            assert await SqlImageRepository(other).mark_ready(image_id, 1, 1, 1)
            await other.rollback()
            for_removal = select(Image.id).with_for_update(skip_locked=True)
            assert (await other.scalars(for_removal)).all() == []
    finally:
        async with factory() as session:
            await session.execute(text("DELETE FROM workspaces"))
            await session.commit()
        await dispose_engine()


async def test_released_image_starts_its_rest_anew(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    old = text("'2020-01-01T00:00:00Z'::timestamptz")
    released = await _image(session, workspace_id, updated_at=old)
    other = await _image(session, workspace_id, updated_at=old)

    await SqlImageRepository(session).release(released)

    rows = await session.execute(select(Image.id, Image.updated_at == func.now()))
    assert {row[0]: row[1] for row in rows} == {released: True, other: False}


async def test_image_queue_counts_pending_and_ages_only_due_ones(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    repository = SqlImageRepository(session)
    long_ago = func.now() - timedelta(hours=1)
    await _image(session, workspace_id, status=ImageStatus.READY, available_at=long_ago)
    await _image(session, workspace_id, available_at=long_ago)
    empty = await repository.queue_state()
    pending = ImageStatus.PENDING
    later = func.now() + timedelta(hours=1)
    await _image(session, workspace_id, status=pending, available_at=later)
    postponed = await repository.queue_state()
    due = func.now() - timedelta(seconds=90)
    await _image(session, workspace_id, status=pending, available_at=due)

    state = await repository.queue_state()

    assert empty == QueueStateDTO(pending=0, oldest_seconds=0.0)
    assert postponed == QueueStateDTO(pending=1, oldest_seconds=0.0)
    assert state == QueueStateDTO(pending=2, oldest_seconds=90.0)
