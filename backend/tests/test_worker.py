import asyncio
import os
import re
import signal
import sys
import time
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path

import pytest
from metrics_probe import free_port, scrape_until
from smtp_stub import StubSmtp
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.idempotency import IDEMPOTENCY_PURGE_BATCH
from app.modules.identity.domain.enums import EmailJobStatus, EmailPurpose
from app.modules.identity.infrastructure.models import EmailJob
from app.modules.identity.infrastructure.repositories.email_jobs import SqlEmailJobRepository
from app.modules.identity.infrastructure.repositories.users import SqlUserRepository
from app.workers.worker import _check_lease

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
async def factory(
    migrated_schema: None, _point_redis_at_container: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    yield async_sessionmaker(get_engine(), expire_on_commit=False)

    async with get_engine().begin() as connection:
        await connection.execute(text("TRUNCATE users, workspaces CASCADE"))
    await dispose_engine()


@pytest.fixture
async def smtp() -> AsyncIterator[tuple[StubSmtp, int]]:
    stub = StubSmtp()
    server = await asyncio.start_server(stub.handle, "127.0.0.1", 0)

    yield stub, server.sockets[0].getsockname()[1]

    server.close()
    await server.wait_closed()


async def _spawn(port: int, **env: str) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.workers.worker",
        cwd=BACKEND,
        env={
            **os.environ,
            "MAIL__HOST": "127.0.0.1",
            "MAIL__PORT": str(port),
            "MAIL__TLS": "none",
            "MAIL_WORKER__POLL_INTERVAL_SECONDS": "0.2",
            **env,
        },
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )


async def _finish(
    process: asyncio.subprocess.Process, sig: int | None = None
) -> tuple[int | None, str]:
    if sig is not None:
        process.send_signal(sig)
    output, _ = await asyncio.wait_for(process.communicate(), timeout=15)
    return process.returncode, output.decode()


async def _queue(factory: async_sessionmaker[AsyncSession], **values: object) -> None:
    async with factory() as session:
        user_id = await SqlUserRepository(session).create(
            f"cook-{time.monotonic_ns()}@example.org", "Cook"
        )
        assert user_id is not None
        await SqlEmailJobRepository(session).enqueue(EmailPurpose.EMAIL_CONFIRM, user_id)
        if values:
            await session.execute(
                update(EmailJob).where(EmailJob.user_id == user_id).values(**values)
            )
        await session.commit()


async def _jobs(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        count = await session.scalar(select(func.count()).select_from(EmailJob))
    return int(count or 0)


async def _until_empty(factory: async_sessionmaker[AsyncSession], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if await _jobs(factory) == 0:
            return True
        await asyncio.sleep(0.1)
    return False


def test_lease_longer_than_a_slow_batch_is_accepted() -> None:
    _check_lease(batch_size=10, lease_seconds=101)


@pytest.mark.parametrize(("batch_size", "lease_seconds"), [(10, 100), (10, 60), (30, 299)])
def test_lease_shorter_than_a_slow_batch_is_refused(batch_size: int, lease_seconds: float) -> None:
    with pytest.raises(ValueError, match="MAIL_WORKER__LEASE_SECONDS"):
        _check_lease(batch_size=batch_size, lease_seconds=lease_seconds)


async def test_worker_sends_queued_letters_and_stops_cleanly(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    stub, port = smtp
    await _queue(factory)
    await _queue(factory)
    process = await _spawn(port)

    emptied = await _until_empty(factory, 10)
    code, output = await _finish(process, signal.SIGINT)

    assert emptied
    assert len(stub.messages) == 2
    assert code == 0
    assert "worker.started" in output
    assert "worker.stopped" in output
    assert "Traceback" not in output
    assert "@example.org" not in output


async def test_idle_worker_stops_at_once_on_sigterm(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    _, port = smtp
    process = await _spawn(port, MAIL_WORKER__POLL_INTERVAL_SECONDS="30")
    await asyncio.sleep(2)
    started = time.monotonic()

    code, output = await _finish(process, signal.SIGTERM)

    assert code == 0
    assert time.monotonic() - started < 3
    assert "worker.stopped" in output


async def test_worker_serves_metrics_while_it_runs(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    _, port = smtp
    metrics_port = free_port()
    process = await _spawn(port, METRICS__ENABLED="true", METRICS__WORKER_PORT=str(metrics_port))

    body = await scrape_until(metrics_port, 'queue_pending{queue="mail"}')
    code, output = await _finish(process, signal.SIGTERM)

    assert "db_pool_connections_max 15.0" in body
    assert 'worker_heartbeat_timestamp_seconds{worker="mail"}' in body
    assert code == 0, output
    assert "Traceback" not in output


class Collector:
    def __init__(self) -> None:
        self.received = b""

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while head := await reader.readuntil(b"\r\n\r\n"):
            length = re.search(rb"(?i)content-length: (\d+)", head)
            assert length is not None
            self.received += await reader.readexactly(int(length[1]))
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 0\r\nconnection: close\r\n\r\n")
            await writer.drain()
            break
        writer.close()


async def test_worker_sends_a_trace_of_every_letter_to_the_collector(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    _, port = smtp
    collector = Collector()
    server = await asyncio.start_server(collector.handle, "127.0.0.1", 0)
    endpoint = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/traces"
    await _queue(factory)
    process = await _spawn(port, TRACING__ENABLED="true", TRACING__ENDPOINT=endpoint)

    emptied = await _until_empty(factory, 10)
    code, output = await _finish(process, signal.SIGTERM)
    server.close()
    await server.wait_closed()

    assert emptied
    assert code == 0, output
    assert b"beloved-recipes-worker" in collector.received
    assert collector.received.count(b"mail.deliver") == 1
    assert b"email_confirm" in collector.received
    assert b"@example.org" not in collector.received
    assert re.search(r"mail\.sent.*trace_id", output)


async def test_worker_records_only_the_configured_share_of_traces(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    _, port = smtp
    collector = Collector()
    server = await asyncio.start_server(collector.handle, "127.0.0.1", 0)
    endpoint = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/traces"
    await _queue(factory)
    process = await _spawn(
        port,
        TRACING__ENABLED="true",
        TRACING__ENDPOINT=endpoint,
        TRACING__SAMPLE_RATIO="0",
    )

    emptied = await _until_empty(factory, 10)
    code, output = await _finish(process, signal.SIGTERM)
    server.close()
    await server.wait_closed()

    assert emptied
    assert code == 0, output
    assert collector.received == b""
    assert "trace_id" not in output


async def test_worker_stops_soon_when_the_collector_is_down(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    _, port = smtp
    endpoint = f"http://127.0.0.1:{free_port()}/v1/traces"
    await _queue(factory)
    process = await _spawn(port, TRACING__ENABLED="true", TRACING__ENDPOINT=endpoint)

    emptied = await _until_empty(factory, 10)
    started = time.monotonic()
    code, output = await _finish(process, signal.SIGTERM)

    assert emptied
    assert code == 0, output
    assert time.monotonic() - started < 5


async def test_worker_refuses_to_start_on_a_busy_metrics_port(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    _, port = smtp

    code, output = await _finish(
        await _spawn(port, METRICS__ENABLED="true", METRICS__WORKER_PORT=str(port))
    )

    assert code == 1
    assert f"Metrics cannot be served on 127.0.0.1:{port}" in output
    assert "worker.started" not in output


async def test_worker_refuses_to_start_with_a_short_lease(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    _, port = smtp
    await _queue(factory)

    code, output = await _finish(await _spawn(port, MAIL_WORKER__LEASE_SECONDS="50"))

    assert code == 1
    assert "MAIL_WORKER__LEASE_SECONDS" in output
    assert await _jobs(factory) == 1


async def test_worker_survives_an_unreachable_database(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    _, port = smtp
    process = await _spawn(port, DB__PORT="1")
    await asyncio.sleep(3)
    alive = process.returncode is None

    code, output = await _finish(process, signal.SIGTERM)

    assert alive
    assert output.count("worker.batch_failed") >= 2
    assert code == 0


async def test_worker_cleans_expired_rows_on_start(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    _, port = smtp
    await _queue(
        factory,
        status=EmailJobStatus.FAILED,
        updated_at=func.now() - timedelta(days=31),
    )
    await _queue(
        factory,
        status=EmailJobStatus.FAILED,
        updated_at=func.now() - timedelta(days=5),
    )
    process = await _spawn(port)
    await asyncio.sleep(2)

    code, output = await _finish(process, signal.SIGTERM)

    assert "worker.cleanup_done" in output
    assert await _jobs(factory) == 1
    assert code == 0


async def _invite(factory: async_sessionmaker[AsyncSession], revoked_days_ago: int) -> None:
    async with factory() as session:
        workspace_id = await session.scalar(
            text("INSERT INTO workspaces (id, name) VALUES (gen_random_uuid(), 'Дом') RETURNING id")
        )
        await session.execute(
            text(
                "INSERT INTO invites (id, workspace_id, token_hash, expires_at, revoked_at)"
                " VALUES (gen_random_uuid(), :ws, :hash, now() + interval '7 days',"
                " now() - make_interval(days => :days))"
            ),
            {"ws": workspace_id, "hash": os.urandom(32), "days": revoked_days_ago},
        )
        await session.commit()


async def _invites(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        found = await session.scalar(text("SELECT count(*) FROM invites"))
    return int(found or 0)


async def test_worker_removes_old_invites_on_start(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    _, port = smtp
    await _invite(factory, revoked_days_ago=31)
    await _invite(factory, revoked_days_ago=5)
    process = await _spawn(port)
    await asyncio.sleep(2)

    code, output = await _finish(process, signal.SIGTERM)

    assert "worker.cleanup_done" in output
    assert await _invites(factory) == 1
    assert code == 0


async def _idempotency_keys(
    factory: async_sessionmaker[AsyncSession], prefix: str, count: int, expires: timedelta
) -> None:
    async with factory() as session:
        user_id = await SqlUserRepository(session).create(
            f"cook-{time.monotonic_ns()}@example.org", "Cook"
        )
        await session.execute(
            text(
                "INSERT INTO idempotency_keys (user_id, key, fingerprint, expires_at)"
                " SELECT :user, :prefix || n, :fingerprint, now() + :expires"
                " FROM generate_series(1, :count) AS n"
            ),
            {
                "user": user_id,
                "prefix": prefix,
                "fingerprint": b"f" * 32,
                "expires": expires,
                "count": count,
            },
        )
        await session.commit()


async def _remaining_keys(factory: async_sessionmaker[AsyncSession]) -> list[str]:
    async with factory() as session:
        rows = await session.scalars(text("SELECT key FROM idempotency_keys ORDER BY key"))
    return list(rows)


async def test_worker_purges_expired_idempotency_keys_past_one_batch(
    factory: async_sessionmaker[AsyncSession], smtp: tuple[StubSmtp, int]
) -> None:
    _, port = smtp
    await _idempotency_keys(factory, "old-", IDEMPOTENCY_PURGE_BATCH + 1, timedelta(seconds=-1))
    await _idempotency_keys(factory, "live-", 2, timedelta(minutes=1))
    process = await _spawn(port)
    await asyncio.sleep(3)

    code, output = await _finish(process, signal.SIGTERM)

    plain = re.sub(r"\x1b\[[0-9;]*m", "", output)
    assert f"idempotency_keys_removed={IDEMPOTENCY_PURGE_BATCH + 1}" in plain.split()
    assert await _remaining_keys(factory) == ["live-1", "live-2"]
    assert code == 0
