import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.core.config import get_settings
from app.core.exception_rendering import render_exception

EMAIL = "cook@secret.example"
WRONG_NUMBER = "not-a-number-secret"
HIDDEN = "<message hidden>"


@pytest.fixture
async def connection(_point_at_container: None) -> AsyncIterator[AsyncConnection]:
    engine = create_async_engine(get_settings().db.dsn)
    async with engine.connect() as opened:
        await opened.execute(
            text("CREATE TEMP TABLE guests (email text CONSTRAINT guests_email_key UNIQUE)")
        )
        yield opened
    await engine.dispose()


async def _insert_twice(connection: AsyncConnection) -> None:
    for _ in range(2):
        await connection.execute(text("INSERT INTO guests VALUES (:email)"), {"email": EMAIL})


async def _send_wrong_type(connection: AsyncConnection) -> None:
    await connection.execute(text("SELECT CAST(:number AS integer)"), {"number": WRONG_NUMBER})


def _fail_cleanup() -> None:
    raise RuntimeError("cleanup failed")


async def _caught(action: Callable[[], Awaitable[None]]) -> Exception:
    try:
        await action()
    except Exception as error:
        return error
    raise AssertionError("nothing was raised")


async def test_duplicate_is_described_without_the_value(connection: AsyncConnection) -> None:
    error = await _caught(lambda: _insert_twice(connection))

    rendered = render_exception(error)

    assert isinstance(error, IntegrityError)
    assert EMAIL in str(error)
    assert EMAIL not in rendered
    assert f"sqlalchemy.exc.IntegrityError: {HIDDEN}" in rendered
    assert "asyncpg.exceptions.UniqueViolationError" in rendered
    assert "sqlstate=23505" in rendered
    assert "constraint_name=guests_email_key" in rendered
    assert "in _insert_twice" in rendered


async def test_value_of_a_wrong_type_is_hidden(connection: AsyncConnection) -> None:
    error = await _caught(lambda: _send_wrong_type(connection))

    rendered = render_exception(error)

    assert isinstance(error, DBAPIError)
    assert WRONG_NUMBER in str(error)
    assert WRONG_NUMBER not in rendered
    assert "asyncpg.exceptions.DataError" in rendered


async def test_driver_error_on_its_own_is_hidden(connection: AsyncConnection) -> None:
    error = await _caught(lambda: _insert_twice(connection))
    assert isinstance(error, IntegrityError)
    wrapper = error.orig
    assert wrapper is not None
    driver_error = wrapper.__cause__
    assert driver_error is not None
    wrapper.__cause__ = None

    assert EMAIL in str(wrapper)
    assert EMAIL not in render_exception(wrapper)
    assert EMAIL in str(driver_error.__dict__)
    assert EMAIL not in render_exception(driver_error)


async def test_error_raised_from_a_database_error_keeps_its_own_text(
    connection: AsyncConnection,
) -> None:
    async def act() -> None:
        try:
            await _insert_twice(connection)
        except IntegrityError as error:
            raise RuntimeError("the guest is not saved") from error

    rendered = render_exception(await _caught(act))

    assert EMAIL not in rendered
    assert rendered.endswith("RuntimeError: the guest is not saved")
    assert "direct cause of the following exception" in rendered


async def test_error_raised_while_handling_a_database_error_keeps_its_own_text(
    connection: AsyncConnection,
) -> None:
    async def act() -> None:
        try:
            await _insert_twice(connection)
        except IntegrityError:
            _fail_cleanup()

    rendered = render_exception(await _caught(act))

    assert EMAIL not in rendered
    assert "sqlstate=23505" in rendered
    assert "During handling of the above exception" in rendered
    assert rendered.endswith("RuntimeError: cleanup failed")


async def test_database_error_inside_a_group_is_hidden(connection: AsyncConnection) -> None:
    async def act() -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(_insert_twice(connection))

    error = await _caught(act)

    rendered = render_exception(error)

    assert isinstance(error, ExceptionGroup)
    assert EMAIL not in rendered
    assert "sqlstate=23505" in rendered
    assert "Exception 1 of the group" in rendered


async def test_what_a_database_error_was_caused_by_is_hidden_too() -> None:
    error = DBAPIError("SELECT 1", {}, Exception("driver"))
    error.__cause__ = ValueError(EMAIL)

    rendered = render_exception(error)

    assert EMAIL not in rendered
    assert f"builtins.ValueError: {HIDDEN}" in rendered


async def test_ordinary_error_is_rendered_in_full() -> None:
    async def act() -> None:
        try:
            raise KeyError("first")
        except KeyError as error:
            raise ValueError("second") from error

    rendered = render_exception(await _caught(act))

    assert "KeyError: 'first'" in rendered
    assert rendered.endswith("ValueError: second")
    assert rendered.count("Traceback (most recent call last):") == 2
    assert HIDDEN not in rendered


async def test_suppressed_context_is_not_rendered() -> None:
    async def act() -> None:
        try:
            raise KeyError("noise")
        except KeyError:
            raise ValueError("signal") from None

    assert "noise" not in render_exception(await _caught(act))


def test_looped_chain_is_rendered_once() -> None:
    first, second = ValueError("first"), ValueError("second")
    first.__cause__, second.__cause__ = second, first

    rendered = render_exception(first)

    assert rendered.count("ValueError: first") == 1
    assert rendered.count("ValueError: second") == 1
