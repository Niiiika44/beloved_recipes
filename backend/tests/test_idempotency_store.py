import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.idempotency import IDEMPOTENCY_TTL, IdempotencyClaim
from app.core.idempotency_models import IdempotencyKey
from app.core.idempotency_store import claim, find, purge_expired, save_response
from app.modules.identity.infrastructure.models import User


@pytest.fixture
async def session(migrated_schema: None) -> AsyncIterator[AsyncSession]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_session_factory()() as instance:
        yield instance
        await instance.rollback()
    await dispose_engine()


@pytest.fixture
async def committing_factory(
    migrated_schema: None,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    yield get_session_factory()

    async with get_engine().begin() as connection:
        await connection.execute(text("TRUNCATE users CASCADE"))
    await dispose_engine()


async def _user(session: AsyncSession) -> uuid.UUID:
    suffix = uuid.uuid4().hex[:8]
    user = User(email=f"cook-{suffix}@example.com", display_name=f"Cook {suffix}")
    session.add(user)
    await session.flush()
    return user.id


def _claim(
    user_id: uuid.UUID, key: str = "key-1", fingerprint: bytes = b"f" * 32
) -> IdempotencyClaim:
    return IdempotencyClaim(user_id=user_id, key=key, fingerprint=fingerprint)


async def _keys(session: AsyncSession) -> list[str]:
    result = await session.execute(select(IdempotencyKey.key).order_by(IdempotencyKey.key))
    return list(result.scalars())


async def test_first_claim_wins_and_a_repeat_loses(session: AsyncSession) -> None:
    user_id = await _user(session)

    first = await claim(session, _claim(user_id))
    repeat = await claim(session, _claim(user_id, fingerprint=b"o" * 32))

    assert (first, repeat) == (True, False)
    stored = await find(session, user_id, "key-1")
    assert stored is not None
    assert stored.fingerprint == b"f" * 32


async def test_claims_repeat_reliably_on_one_connection(session: AsyncSession) -> None:
    user_id = await _user(session)

    fresh = [await claim(session, _claim(user_id, f"key-{index}")) for index in range(7)]
    repeated = [await claim(session, _claim(user_id, f"key-{index}")) for index in range(7)]

    assert fresh == [True] * 7
    assert repeated == [False] * 7


async def test_claimed_key_has_no_response_and_lives_a_day(session: AsyncSession) -> None:
    user_id = await _user(session)
    await claim(session, _claim(user_id))

    stored = await find(session, user_id, "key-1")
    times = select(IdempotencyKey.created_at, IdempotencyKey.expires_at)
    row = (await session.execute(times)).one()

    assert stored is not None
    assert (stored.response_status, stored.response_headers, stored.response_body) == (
        None,
        None,
        None,
    )
    assert row.expires_at - row.created_at == IDEMPOTENCY_TTL


async def test_key_belongs_to_its_user(session: AsyncSession) -> None:
    owner = await _user(session)
    other = await _user(session)
    await claim(session, _claim(owner))

    assert await find(session, other, "key-1") is None
    assert await find(session, owner, "unknown") is None
    assert await claim(session, _claim(other)) is True


async def test_saved_response_fills_only_its_key(session: AsyncSession) -> None:
    user_id = await _user(session)
    await claim(session, _claim(user_id, "saved"))
    await claim(session, _claim(user_id, "untouched"))

    await save_response(session, _claim(user_id, "saved"), 201, {"location": "/w/1"}, b'{"id":"1"}')

    saved = await find(session, user_id, "saved")
    untouched = await find(session, user_id, "untouched")
    assert saved is not None
    assert (saved.response_status, saved.response_headers, saved.response_body) == (
        201,
        {"location": "/w/1"},
        b'{"id":"1"}',
    )
    assert untouched is not None
    assert untouched.response_status is None


@pytest.mark.parametrize("body", [None, b""], ids=["withheld", "empty"])
async def test_saved_body_keeps_the_difference_between_none_and_empty(
    session: AsyncSession, body: bytes | None
) -> None:
    user_id = await _user(session)
    await claim(session, _claim(user_id))

    await save_response(session, _claim(user_id), 204, {}, body)

    stored = await find(session, user_id, "key-1")
    assert stored is not None
    assert (stored.response_status, stored.response_body) == (204, body)


async def _waiting_for_a_lock(factory: async_sessionmaker[AsyncSession]) -> None:
    async with asyncio.timeout(5):
        while True:
            async with factory() as observer:
                waiting = await observer.scalar(
                    text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")
                )
            if waiting:
                return
            await asyncio.sleep(0.01)


@pytest.mark.parametrize(("first_commits", "second_wins"), [(True, False), (False, True)])
async def test_parallel_claim_waits_for_the_first_and_follows_its_outcome(
    committing_factory: async_sessionmaker[AsyncSession], first_commits: bool, second_wins: bool
) -> None:
    async with committing_factory() as session:
        user_id = await _user(session)
        await session.commit()

    async def second() -> bool:
        async with committing_factory() as other:
            won = await claim(other, _claim(user_id))
            await other.commit()
            return won

    async with committing_factory() as first:
        await claim(first, _claim(user_id))
        racing = asyncio.create_task(second())
        try:
            await _waiting_for_a_lock(committing_factory)
            waited = not racing.done()
        finally:
            if first_commits:
                await first.commit()
            else:
                await first.rollback()
    async with asyncio.timeout(5):
        outcome = await racing

    assert waited is True
    assert outcome is second_wins


async def test_expired_keys_are_purged_in_batches_and_live_ones_stay(session: AsyncSession) -> None:
    user_id = await _user(session)
    for index in range(25):
        await claim(session, _claim(user_id, f"old-{index:02}"))
    for index in range(3):
        await claim(session, _claim(user_id, f"live-{index}"))
    await session.execute(
        update(IdempotencyKey)
        .where(IdempotencyKey.key.like("old-%"))
        .values(expires_at=func.now() - timedelta(seconds=1))
    )

    batches = [await purge_expired(session, batch=10) for _ in range(4)]

    assert batches == [10, 10, 5, 0]
    assert await _keys(session) == ["live-0", "live-1", "live-2"]


async def test_key_is_kept_until_it_expires(session: AsyncSession) -> None:
    user_id = await _user(session)
    await claim(session, _claim(user_id, "almost"))
    await session.execute(
        update(IdempotencyKey).values(expires_at=func.now() + timedelta(minutes=1))
    )

    assert await purge_expired(session) == 0
    assert await _keys(session) == ["almost"]


async def test_keys_leave_with_their_user(session: AsyncSession) -> None:
    user_id = await _user(session)
    await claim(session, _claim(user_id))

    await session.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})

    assert await _keys(session) == []
