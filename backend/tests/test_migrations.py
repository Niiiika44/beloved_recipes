import ast
import asyncio
import json
import re
import shutil
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from alembic import command
from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.models import Base
from app.modules.catalog.domain.recipes import title_key

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
ALEMBIC_DIR = ALEMBIC_INI.parent / "alembic"
EXPECTED_TABLES = {
    "users",
    "workspaces",
    "memberships",
    "invites",
    "user_identities",
    "released_nicknames",
    "password_credentials",
    "email_jobs",
    "idempotency_keys",
    "ingredient_categories",
    "ingredients",
    "ingredient_aliases",
    "recipes",
    "recipe_ingredients",
    "tags",
    "recipe_tags",
    "images",
}
REVISION_BEFORE_IDENTITIES = "0001"
REVISION_BEFORE_NICKNAMES = "0002"
REVISION_BEFORE_PASSWORDS = "0003"
REVISION_BEFORE_EMAIL_JOBS = "0004"
REVISION_BEFORE_CREDENTIALS_VERSION = "0005"
REVISION_BEFORE_GOOGLE_LINKED = "0006"
REVISION_BEFORE_OWNER_ROLE = "0007"
REVISION_BEFORE_INVITE_EMAIL_DROP = "0008"
REVISION_BEFORE_IDEMPOTENCY_KEYS = "0009"
REVISION_BEFORE_CATALOG = "0010"
REVISION_BEFORE_SEED = "0011"
REVISION_BEFORE_RECIPES = "0012"
REVISION_BEFORE_TAGS = "0013"
REVISION_BEFORE_RECIPE_INDEXES = "0014"
REVISION_BEFORE_SEARCH_TITLE = "0015"
REVISION_BEFORE_IMAGES = "0016"
REVISION_BEFORE_IMAGE_PROCESSING = "0017"
REVISION_BEFORE_RECIPE_IMAGE = "0018"
REVISION_BEFORE_DELETED_WORKSPACES = "0019"
SEED_SNAPSHOT = ALEMBIC_DIR / "versions" / "data" / "0012_ingredients.json"
PASSWORD_HASH = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$aGFzaGhhc2hoYXNo"


def _config() -> Config:
    return Config(str(ALEMBIC_INI))


async def _migrate(step: Callable[[Config, str], None], revision: str) -> None:
    await dispose_engine()
    await asyncio.to_thread(step, _config(), revision)
    get_engine.cache_clear()
    get_session_factory.cache_clear()


@pytest.fixture(scope="module")
def migrated(_point_at_container: None) -> Iterator[None]:
    command.upgrade(_config(), "head")

    yield

    command.downgrade(_config(), "base")


@pytest.fixture(autouse=True)
async def _fresh_engine(migrated: None) -> AsyncIterator[None]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    yield

    await dispose_engine()


@pytest.fixture
async def _restores_head(_fresh_engine: None) -> AsyncIterator[None]:
    yield

    async with get_engine().begin() as connection:
        await connection.execute(text("DELETE FROM workspaces"))
        await connection.execute(text("DELETE FROM users"))
        if "released_nicknames" in await _tables(connection):
            await connection.execute(text("DELETE FROM released_nicknames"))
    await _migrate(command.upgrade, "head")


async def _tables(connection: AsyncConnection) -> set[str]:
    rows = await connection.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    )
    return {row[0] for row in rows}


async def _type_exists(connection: AsyncConnection, name: str) -> bool:
    found = await connection.execute(
        text("SELECT 1 FROM pg_type WHERE typname = :name"), {"name": name}
    )
    return found.first() is not None


async def _new_user(connection: AsyncConnection, email: str) -> uuid.UUID:
    identifier = uuid.uuid7()
    await connection.execute(
        text("INSERT INTO users (id, email, display_name) VALUES (:id, :email, :name)"),
        {"id": identifier, "email": email, "name": "кто-то"},
    )
    return identifier


async def _new_identity(connection: AsyncConnection, user_id: uuid.UUID, subject: str) -> None:
    await connection.execute(
        text(
            "INSERT INTO user_identities (id, user_id, provider, subject)"
            " VALUES (:id, :user, 'google', :subject)"
        ),
        {"id": uuid.uuid7(), "user": user_id, "subject": subject},
    )


async def _new_user_before_identities(connection: AsyncConnection, email: str, sub: str) -> None:
    await connection.execute(
        text(
            "INSERT INTO users (id, email, google_sub, display_name)"
            " VALUES (:id, :email, :sub, :name)"
        ),
        {"id": uuid.uuid7(), "email": email, "sub": sub, "name": "кто-то"},
    )


async def _set_nickname(connection: AsyncConnection, user_id: uuid.UUID, nickname: str) -> None:
    await connection.execute(
        text("UPDATE users SET nickname = :nickname WHERE id = :id"),
        {"nickname": nickname, "id": user_id},
    )


async def _quarantine(connection: AsyncConnection, nickname: str, user_id: uuid.UUID) -> None:
    await connection.execute(
        text("INSERT INTO released_nicknames (nickname, released_by) VALUES (:nickname, :user)"),
        {"nickname": nickname, "user": user_id},
    )


async def _set_password(connection: AsyncConnection, user_id: uuid.UUID) -> None:
    await connection.execute(
        text("INSERT INTO password_credentials (user_id, password_hash) VALUES (:user, :hash)"),
        {"user": user_id, "hash": PASSWORD_HASH},
    )


async def _new_job(
    connection: AsyncConnection, user_id: uuid.UUID, purpose: str = "password_reset"
) -> uuid.UUID:
    identifier = uuid.uuid7()
    await connection.execute(
        text("INSERT INTO email_jobs (id, user_id, purpose) VALUES (:id, :user, :purpose)"),
        {"id": identifier, "user": user_id, "purpose": purpose},
    )
    return identifier


async def _fail_job(connection: AsyncConnection, job_id: uuid.UUID) -> None:
    await connection.execute(
        text("UPDATE email_jobs SET status = 'failed' WHERE id = :id"), {"id": job_id}
    )


async def _users_columns(connection: AsyncConnection) -> set[str]:
    rows = await connection.execute(
        text("SELECT column_name FROM information_schema.columns WHERE table_name = 'users'")
    )
    return {row[0] for row in rows}


async def _new_workspace(connection: AsyncConnection) -> uuid.UUID:
    identifier = uuid.uuid7()
    await connection.execute(
        text("INSERT INTO workspaces (id, name) VALUES (:id, :name)"),
        {"id": identifier, "name": "кухня"},
    )
    return identifier


async def _new_workspace_before_owner_role(
    connection: AsyncConnection, owner_id: uuid.UUID
) -> uuid.UUID:
    identifier = uuid.uuid7()
    await connection.execute(
        text("INSERT INTO workspaces (id, name, owner_id) VALUES (:id, :name, :owner)"),
        {"id": identifier, "name": "кухня", "owner": owner_id},
    )
    return identifier


async def _join(
    connection: AsyncConnection, user_id: uuid.UUID, workspace_id: uuid.UUID, role: str = "member"
) -> None:
    await connection.execute(
        text(
            "INSERT INTO memberships (user_id, workspace_id, role)"
            " VALUES (:user, :workspace, :role)"
        ),
        {"user": user_id, "workspace": workspace_id, "role": role},
    )


async def test_migration_creates_expected_tables() -> None:
    async with get_engine().connect() as connection:
        assert await _tables(connection) >= EXPECTED_TABLES


async def test_enum_stores_values_not_member_names() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(text("SELECT unnest(enum_range(NULL::workspace_role))"))

    assert [row[0] for row in rows] == ["owner", "member"]


async def test_membership_primary_key_is_user_id_only() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text("""
                SELECT a.attname FROM pg_index i
                JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
                WHERE i.indrelid = 'memberships'::regclass AND i.indisprimary
            """)
        )

    assert [row[0] for row in rows] == ["user_id"]


async def test_constraint_names_follow_convention() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text("""
                SELECT conname FROM pg_constraint
                WHERE conrelid = 'invites'::regclass AND contype IN ('p', 'f', 'u')
            """)
        )

    assert {row[0] for row in rows} == {
        "invites_pkey",
        "invites_token_hash_key",
        "invites_workspace_id_fkey",
        "invites_created_by_fkey",
        "invites_used_by_fkey",
    }


async def test_email_is_unique_ignoring_case() -> None:
    async with get_engine().begin() as connection:
        await _new_user(connection, "Nika@Example.COM")

        with pytest.raises(IntegrityError):
            await _new_user(connection, "nika@example.com")


async def test_emails_differing_beyond_case_coexist() -> None:
    async with get_engine().begin() as connection:
        await _new_user(connection, "one@example.com")
        await _new_user(connection, "two@example.com")

        count = await connection.execute(
            text("SELECT count(*) FROM users WHERE email LIKE '%@example.com'")
        )
        assert count.scalar_one() == 2
        await connection.rollback()


async def test_user_cannot_belong_to_two_workspaces() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "double@example.com")
        first = await _new_workspace(connection)
        second = await _new_workspace(connection)
        await _join(connection, user_id, first)

        with pytest.raises(IntegrityError):
            await _join(connection, user_id, second)


async def test_deleting_user_removes_membership() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        workspace_id = await _new_workspace(connection)
        member_id = await _new_user(connection, "member@example.com")
        await _join(connection, member_id, workspace_id)

        await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": member_id})

        left = await connection.execute(
            text("SELECT count(*) FROM memberships WHERE user_id = :id"), {"id": member_id}
        )
        assert left.scalar_one() == 0
        await session.rollback()


async def test_deleting_owner_leaves_the_workspace_without_owner() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        owner_id = await _new_user(connection, "leaving-owner@example.com")
        workspace_id = await _new_workspace(connection)
        await _join(connection, owner_id, workspace_id, role="owner")

        await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": owner_id})

        memberships = await connection.scalar(
            text("SELECT count(*) FROM memberships WHERE workspace_id = :id"), {"id": workspace_id}
        )
        workspaces = await connection.scalar(
            text("SELECT count(*) FROM workspaces WHERE id = :id"), {"id": workspace_id}
        )
        assert memberships == 0
        assert workspaces == 1
        await session.rollback()


async def test_deleting_invite_author_keeps_the_invite() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        workspace_id = await _new_workspace(connection)
        author_id = await _new_user(connection, "author@example.com")
        invite_id = uuid.uuid7()
        await connection.execute(
            text(
                "INSERT INTO invites (id, workspace_id, token_hash, created_by, expires_at)"
                " VALUES (:id, :workspace, :hash, :author, :expires)"
            ),
            {
                "id": invite_id,
                "workspace": workspace_id,
                "hash": b"\x01" * 32,
                "author": author_id,
                "expires": datetime.now(UTC) + timedelta(days=7),
            },
        )

        await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": author_id})

        row = await connection.execute(
            text("SELECT created_by FROM invites WHERE id = :id"), {"id": invite_id}
        )
        assert row.scalar_one() is None
        await session.rollback()


async def test_models_and_schema_do_not_drift() -> None:
    def _diff(sync_connection: Any) -> list[Any]:
        context = MigrationContext.configure(sync_connection)
        return list(compare_metadata(context, Base.metadata))

    async with get_engine().connect() as connection:
        differences = await connection.run_sync(_diff)

    assert differences == []


async def test_downgrade_removes_tables_and_enum_type() -> None:
    await dispose_engine()
    await asyncio.to_thread(command.downgrade, _config(), "base")

    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_engine().connect() as connection:
        assert not (EXPECTED_TABLES & await _tables(connection))
        assert not await _type_exists(connection, "workspace_role")
        assert not await _type_exists(connection, "identity_provider")

    await dispose_engine()
    await asyncio.to_thread(command.upgrade, _config(), "head")

    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_engine().connect() as connection:
        assert await _tables(connection) >= EXPECTED_TABLES
        assert await _type_exists(connection, "workspace_role")
        assert await _type_exists(connection, "identity_provider")


async def test_identity_provider_stores_values_not_member_names() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(text("SELECT unnest(enum_range(NULL::identity_provider))"))

    assert [row[0] for row in rows] == ["google"]


async def test_user_identity_constraint_names_are_explicit() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text("""
                SELECT conname FROM pg_constraint
                WHERE conrelid = 'user_identities'::regclass AND contype IN ('p', 'f', 'u')
            """)
        )

    assert {row[0] for row in rows} == {
        "user_identities_pkey",
        "user_identities_user_id_fkey",
        "user_identities_provider_subject_key",
        "user_identities_user_id_provider_key",
    }


async def test_google_account_belongs_to_one_user() -> None:
    async with get_engine().begin() as connection:
        first = await _new_user(connection, "first@example.com")
        second = await _new_user(connection, "second@example.com")
        await _new_identity(connection, first, "shared-sub")

        with pytest.raises(IntegrityError):
            await _new_identity(connection, second, "shared-sub")


async def test_user_cannot_have_two_identities_of_one_provider() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "twice@example.com")
        await _new_identity(connection, user_id, "old-sub")

        with pytest.raises(IntegrityError):
            await _new_identity(connection, user_id, "new-sub")


async def test_deleting_user_removes_identities() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        user_id = await _new_user(connection, "leaving@example.com")
        await _new_identity(connection, user_id, "leaving-sub")

        await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})

        left = await connection.execute(
            text("SELECT count(*) FROM user_identities WHERE user_id = :id"), {"id": user_id}
        )
        assert left.scalar_one() == 0
        await session.rollback()


async def test_new_user_starts_with_unverified_email() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        user_id = await _new_user(connection, "fresh@example.com")

        verified_at = await connection.execute(
            text("SELECT email_verified_at FROM users WHERE id = :id"), {"id": user_id}
        )
        assert verified_at.scalar_one() is None
        await session.rollback()


@pytest.mark.usefixtures("_restores_head")
async def test_upgrade_moves_google_sub_into_identities() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_IDENTITIES)
    async with get_engine().begin() as connection:
        await _new_user_before_identities(connection, "a@example.com", "sub-a")
        await _new_user_before_identities(connection, "b@example.com", "sub-b")

    await _migrate(command.upgrade, "head")

    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text("""
                SELECT u.email, i.id, i.provider::text, i.subject,
                       u.email_verified_at = u.created_at AS verified_at_creation
                FROM users u JOIN user_identities i ON i.user_id = u.id
                ORDER BY u.email
            """)
        )
        moved = rows.all()
        columns = await _users_columns(connection)

    assert [(row.email, row.provider, row.subject) for row in moved] == [
        ("a@example.com", "google", "sub-a"),
        ("b@example.com", "google", "sub-b"),
    ]
    assert all(row.id.version == 7 for row in moved)
    assert all(row.verified_at_creation for row in moved)
    assert "google_sub" not in columns


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_restores_google_sub() -> None:
    async with get_engine().begin() as connection:
        first = await _new_user(connection, "a@example.com")
        second = await _new_user(connection, "b@example.com")
        await _new_identity(connection, first, "sub-a")
        await _new_identity(connection, second, "sub-b")

    await _migrate(command.downgrade, REVISION_BEFORE_IDENTITIES)

    async with get_engine().connect() as connection:
        rows = await connection.execute(text("SELECT email, google_sub FROM users ORDER BY email"))
        restored = [tuple(row) for row in rows]
        nullable = await connection.execute(
            text("""
                SELECT is_nullable FROM information_schema.columns
                WHERE table_name = 'users' AND column_name = 'google_sub'
            """)
        )
        constraint = await connection.execute(
            text("SELECT 1 FROM pg_constraint WHERE conname = 'users_google_sub_key'")
        )
        nullable_value = nullable.scalar_one()
        constraint_found = constraint.first() is not None
        columns = await _users_columns(connection)
        tables = await _tables(connection)
        type_left = await _type_exists(connection, "identity_provider")

    assert restored == [("a@example.com", "sub-a"), ("b@example.com", "sub-b")]
    assert nullable_value == "NO"
    assert constraint_found
    assert "email_verified_at" not in columns
    assert "user_identities" not in tables
    assert not type_left


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_refuses_user_without_google_identity() -> None:
    async with get_engine().begin() as connection:
        with_google = await _new_user(connection, "google@example.com")
        await _new_identity(connection, with_google, "sub-google")
        await _new_user(connection, "password@example.com")

    with pytest.raises(RuntimeError, match="1 users have no Google identity"):
        await _migrate(command.downgrade, REVISION_BEFORE_IDENTITIES)

    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_engine().connect() as connection:
        version = await connection.execute(text("SELECT version_num FROM alembic_version"))
        users = await connection.execute(text("SELECT count(*) FROM users"))
        identities = await connection.execute(text("SELECT count(*) FROM user_identities"))
        assert version.scalar_one() == ScriptDirectory.from_config(_config()).get_current_head()
        assert users.scalar_one() == 2
        assert identities.scalar_one() == 1


async def test_users_without_nickname_coexist() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        await _new_user(connection, "first@example.com")
        await _new_user(connection, "second@example.com")

        count = await connection.execute(text("SELECT count(*) FROM users WHERE nickname IS NULL"))
        assert count.scalar_one() == 2
        await session.rollback()


async def test_nickname_is_unique() -> None:
    async with get_engine().begin() as connection:
        first = await _new_user(connection, "first@example.com")
        second = await _new_user(connection, "second@example.com")
        await _set_nickname(connection, first, "chef.anna")

        with pytest.raises(IntegrityError, match="users_nickname_key"):
            await _set_nickname(connection, second, "chef.anna")


async def test_user_nickname_must_be_lowercase() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "upper@example.com")

        with pytest.raises(IntegrityError, match="users_nickname_lowercase_check"):
            await _set_nickname(connection, user_id, "Chef.Anna")


async def test_quarantined_nickname_must_be_lowercase() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "upper@example.com")

        with pytest.raises(IntegrityError, match="released_nicknames_nickname_lowercase_check"):
            await _quarantine(connection, "Chef.Anna", user_id)


async def test_nickname_is_quarantined_once() -> None:
    async with get_engine().begin() as connection:
        first = await _new_user(connection, "first@example.com")
        second = await _new_user(connection, "second@example.com")
        await _quarantine(connection, "chef.anna", first)

        with pytest.raises(IntegrityError, match="released_nicknames_pkey"):
            await _quarantine(connection, "chef.anna", second)


async def test_quarantine_records_release_time() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        user_id = await _new_user(connection, "released@example.com")
        await _quarantine(connection, "chef.anna", user_id)

        released = await connection.execute(
            text("SELECT released_at = now() FROM released_nicknames WHERE nickname = 'chef.anna'")
        )
        assert released.scalar_one() is True
        await session.rollback()


async def test_quarantine_outlives_deleted_user() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        user_id = await _new_user(connection, "leaving@example.com")
        await _quarantine(connection, "chef.anna", user_id)

        await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})

        row = await connection.execute(
            text("SELECT released_by FROM released_nicknames WHERE nickname = 'chef.anna'")
        )
        assert row.scalar_one() is None
        await session.rollback()


async def test_released_nickname_constraint_names_follow_convention() -> None:
    async with get_engine().connect() as connection:
        constraints = await connection.execute(
            text("""
                SELECT conname FROM pg_constraint
                WHERE conrelid = 'released_nicknames'::regclass AND contype IN ('p', 'f', 'u', 'c')
            """)
        )
        indexes = await connection.execute(
            text("SELECT indexname FROM pg_indexes WHERE tablename = 'released_nicknames'")
        )
        constraint_names = {row[0] for row in constraints}
        index_names = {row[0] for row in indexes}

    assert constraint_names == {
        "released_nicknames_pkey",
        "released_nicknames_released_by_fkey",
        "released_nicknames_nickname_lowercase_check",
    }
    assert "released_nicknames_released_by_idx" in index_names


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_before_nicknames_removes_them() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_NICKNAMES)

    async with get_engine().connect() as connection:
        columns = await _users_columns(connection)
        tables = await _tables(connection)
        constraints = await connection.execute(
            text("SELECT conname FROM pg_constraint WHERE conname LIKE 'users_nickname%'")
        )
        leftover = [row[0] for row in constraints]

    assert "nickname" not in columns
    assert "released_nicknames" not in tables
    assert leftover == []


async def test_user_has_at_most_one_password() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "twice@example.com")
        await _set_password(connection, user_id)

        with pytest.raises(IntegrityError, match="password_credentials_pkey"):
            await _set_password(connection, user_id)


async def test_password_requires_existing_user() -> None:
    async with get_engine().begin() as connection:
        with pytest.raises(IntegrityError, match="password_credentials_user_id_fkey"):
            await _set_password(connection, uuid.uuid7())


async def test_deleting_user_removes_password() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        user_id = await _new_user(connection, "leaving@example.com")
        await _set_password(connection, user_id)

        await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})

        left = await connection.execute(
            text("SELECT count(*) FROM password_credentials WHERE user_id = :id"), {"id": user_id}
        )
        assert left.scalar_one() == 0
        await session.rollback()


async def test_password_timestamps_are_set_by_database() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        user_id = await _new_user(connection, "stamped@example.com")
        await _set_password(connection, user_id)

        row = await connection.execute(
            text(
                "SELECT created_at = now() AND updated_at = now()"
                " FROM password_credentials WHERE user_id = :id"
            ),
            {"id": user_id},
        )
        assert row.scalar_one() is True
        await session.rollback()


async def test_password_constraint_names_follow_convention() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text("""
                SELECT conname FROM pg_constraint
                WHERE conrelid = 'password_credentials'::regclass
                  AND contype IN ('p', 'f', 'u', 'c')
            """)
        )

    assert {row[0] for row in rows} == {
        "password_credentials_pkey",
        "password_credentials_user_id_fkey",
    }


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_before_passwords_removes_table() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_PASSWORDS)

    async with get_engine().connect() as connection:
        tables = await _tables(connection)

    assert "password_credentials" not in tables


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_refuses_while_passwords_exist() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "password@example.com")
        await _set_password(connection, user_id)

    with pytest.raises(RuntimeError, match="1 users have passwords"):
        await _migrate(command.downgrade, REVISION_BEFORE_PASSWORDS)

    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_engine().connect() as connection:
        version = await connection.execute(text("SELECT version_num FROM alembic_version"))
        stored = await connection.execute(text("SELECT password_hash FROM password_credentials"))
        assert version.scalar_one() == ScriptDirectory.from_config(_config()).get_current_head()
        assert stored.scalar_one() == PASSWORD_HASH


async def test_new_email_job_waits_with_defaults() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        user_id = await _new_user(connection, "queued@example.com")
        job_id = await _new_job(connection, user_id)

        row = await connection.execute(
            text(
                "SELECT status::text, attempts, available_at = now(), locked_until, last_error"
                " FROM email_jobs WHERE id = :id"
            ),
            {"id": job_id},
        )
        assert tuple(row.one()) == ("pending", 0, True, None, None)
        await session.rollback()


async def test_email_enums_store_values_not_member_names() -> None:
    async with get_engine().connect() as connection:
        purposes = await connection.execute(text("SELECT unnest(enum_range(NULL::email_purpose))"))
        purpose_values = [row[0] for row in purposes]
        statuses = await connection.execute(
            text("SELECT unnest(enum_range(NULL::email_job_status))")
        )
        status_values = [row[0] for row in statuses]

    assert purpose_values == [
        "email_confirm",
        "password_reset",
        "already_registered",
        "google_linked",
    ]
    assert status_values == ["pending", "failed"]


async def test_one_pending_email_per_user_and_purpose() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "impatient@example.com")
        await _new_job(connection, user_id)

        with pytest.raises(IntegrityError, match="email_jobs_user_id_purpose_pending_key"):
            await _new_job(connection, user_id)


async def test_pending_emails_of_different_purposes_coexist() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        user_id = await _new_user(connection, "busy@example.com")
        await _new_job(connection, user_id, "email_confirm")
        await _new_job(connection, user_id, "password_reset")

        count = await connection.execute(
            text("SELECT count(*) FROM email_jobs WHERE user_id = :id"), {"id": user_id}
        )
        assert count.scalar_one() == 2
        await session.rollback()


async def test_failed_email_does_not_block_a_new_one() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        user_id = await _new_user(connection, "retry@example.com")
        failed = await _new_job(connection, user_id)
        await _fail_job(connection, failed)

        await _new_job(connection, user_id)

        rows = await connection.execute(
            text("SELECT status::text FROM email_jobs WHERE user_id = :id"), {"id": user_id}
        )
        assert sorted(row[0] for row in rows) == ["failed", "pending"]
        await session.rollback()


async def test_enqueue_skips_only_a_pending_duplicate() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        user_id = await _new_user(connection, "twice@example.com")
        enqueue = text(
            "INSERT INTO email_jobs (id, user_id, purpose) VALUES (:id, :user, 'password_reset')"
            " ON CONFLICT (user_id, purpose) WHERE status = 'pending' DO NOTHING"
            " RETURNING id"
        )

        first = (await connection.execute(enqueue, {"id": uuid.uuid7(), "user": user_id})).all()
        second = (await connection.execute(enqueue, {"id": uuid.uuid7(), "user": user_id})).all()
        await _fail_job(connection, first[0].id)
        third = (await connection.execute(enqueue, {"id": uuid.uuid7(), "user": user_id})).all()

        assert (len(first), len(second), len(third)) == (1, 0, 1)
        await session.rollback()


async def test_deleting_user_removes_all_email_jobs() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        user_id = await _new_user(connection, "leaving@example.com")
        failed = await _new_job(connection, user_id, "email_confirm")
        await _fail_job(connection, failed)
        await _new_job(connection, user_id, "password_reset")

        await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})

        left = await connection.execute(
            text("SELECT count(*) FROM email_jobs WHERE user_id = :id"), {"id": user_id}
        )
        assert left.scalar_one() == 0
        await session.rollback()


async def test_email_job_requires_existing_user() -> None:
    async with get_engine().begin() as connection:
        with pytest.raises(IntegrityError, match="email_jobs_user_id_fkey"):
            await _new_job(connection, uuid.uuid7())


async def test_email_job_indexes_are_named_and_partial() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'email_jobs'")
        )
        definitions = {row.indexname: row.indexdef for row in rows}

    assert set(definitions) == {
        "email_jobs_pkey",
        "email_jobs_user_id_idx",
        "email_jobs_user_id_purpose_pending_key",
        "email_jobs_available_at_pending_idx",
    }
    assert "UNIQUE" in definitions["email_jobs_user_id_purpose_pending_key"]
    for name in ("email_jobs_user_id_purpose_pending_key", "email_jobs_available_at_pending_idx"):
        assert "WHERE (status = 'pending'" in definitions[name]
    assert "WHERE" not in definitions["email_jobs_user_id_idx"]


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_before_email_jobs_removes_table_and_types() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_EMAIL_JOBS)

    async with get_engine().connect() as connection:
        tables = await _tables(connection)
        purpose_left = await _type_exists(connection, "email_purpose")
        status_left = await _type_exists(connection, "email_job_status")

    assert "email_jobs" not in tables
    assert not purpose_left
    assert not status_left


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_refuses_while_emails_are_pending() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "waiting@example.com")
        await _new_job(connection, user_id)

    with pytest.raises(RuntimeError, match="1 emails are still pending"):
        await _migrate(command.downgrade, REVISION_BEFORE_EMAIL_JOBS)

    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_engine().connect() as connection:
        version = await connection.execute(text("SELECT version_num FROM alembic_version"))
        jobs = await connection.execute(text("SELECT count(*) FROM email_jobs"))
        assert version.scalar_one() == ScriptDirectory.from_config(_config()).get_current_head()
        assert jobs.scalar_one() == 1


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_drops_failed_emails() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "gave-up@example.com")
        job_id = await _new_job(connection, user_id)
        await _fail_job(connection, job_id)

    await _migrate(command.downgrade, REVISION_BEFORE_EMAIL_JOBS)

    async with get_engine().connect() as connection:
        tables = await _tables(connection)

    assert "email_jobs" not in tables


def test_revisions_are_numbered_in_sequence() -> None:
    script = ScriptDirectory.from_config(_config())

    revisions = sorted(revision.revision for revision in script.walk_revisions())

    assert all(re.fullmatch(r"\d{4}", revision) for revision in revisions)
    assert revisions == [f"{number:04d}" for number in range(1, len(revisions) + 1)]


def test_revision_files_start_with_their_number() -> None:
    script = ScriptDirectory.from_config(_config())

    for revision in script.walk_revisions():
        assert revision.path is not None
        assert Path(revision.path).name.startswith(f"{revision.revision}_")


@pytest.mark.parametrize("autogenerate", [False, True])
async def test_new_revision_gets_next_number(tmp_path: Path, autogenerate: bool) -> None:
    location = tmp_path / "alembic"
    shutil.copytree(ALEMBIC_DIR, location, ignore=shutil.ignore_patterns("__pycache__"))
    config = _config()
    config.set_main_option("script_location", str(location))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None

    await dispose_engine()
    await asyncio.to_thread(command.revision, config, "probe", autogenerate=autogenerate)
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    expected = f"{int(head) + 1:04d}"
    assert (location / "versions" / f"{expected}_probe.py").is_file()
    assert ScriptDirectory.from_config(config).get_current_head() == expected


async def _credentials_version_column(connection: AsyncConnection) -> tuple[str, str, str | None]:
    row = await connection.execute(
        text(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns"
            " WHERE table_name = 'users' AND column_name = 'credentials_version'"
        )
    )
    data_type, nullable, default = row.one()
    return str(data_type), str(nullable), default


async def test_credentials_version_is_a_required_integer_starting_at_zero() -> None:
    async with get_engine().connect() as connection:
        column = await _credentials_version_column(connection)

    assert column == ("integer", "NO", "0")


async def test_new_user_starts_with_credentials_version_zero() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "fresh-version@example.com")
        version = await connection.scalar(
            text("SELECT credentials_version FROM users WHERE id = :id"), {"id": user_id}
        )
        await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})

    assert version == 0


@pytest.mark.usefixtures("_restores_head")
async def test_upgrade_gives_existing_users_version_zero() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_CREDENTIALS_VERSION)
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "before-version@example.com")

    await _migrate(command.upgrade, "head")

    async with get_engine().connect() as connection:
        version = await connection.scalar(
            text("SELECT credentials_version FROM users WHERE id = :id"), {"id": user_id}
        )
    assert version == 0


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_drops_the_column_and_keeps_users() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "kept@example.com")
        await connection.execute(
            text("UPDATE users SET credentials_version = 7 WHERE id = :id"), {"id": user_id}
        )

    await _migrate(command.downgrade, REVISION_BEFORE_CREDENTIALS_VERSION)

    async with get_engine().connect() as connection:
        columns = await _users_columns(connection)
        kept = await connection.scalar(
            text("SELECT count(*) FROM users WHERE id = :id"), {"id": user_id}
        )
    assert "credentials_version" not in columns
    assert kept == 1


async def _purposes(connection: AsyncConnection) -> list[str]:
    rows = await connection.execute(text("SELECT unnest(enum_range(NULL::email_purpose))"))
    return [row[0] for row in rows]


async def _job_count(connection: AsyncConnection) -> int:
    return int(await connection.scalar(text("SELECT count(*) FROM email_jobs")) or 0)


async def test_google_linked_letter_can_be_queued() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "linked@example.com")
        await _new_job(connection, user_id, "google_linked")
        purpose = await connection.scalar(
            text("SELECT purpose::text FROM email_jobs WHERE user_id = :id"), {"id": user_id}
        )
        await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})

    assert purpose == "google_linked"


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_removes_the_value_and_keeps_other_letters() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "letters@example.com")
        await _new_job(connection, user_id, "password_reset")
        linked = await _new_job(connection, user_id, "google_linked")
        await _fail_job(connection, linked)

    await _migrate(command.downgrade, REVISION_BEFORE_GOOGLE_LINKED)

    async with get_engine().connect() as connection:
        purposes = await _purposes(connection)
        left = await connection.execute(text("SELECT purpose::text FROM email_jobs"))
        left_purposes = [row[0] for row in left]
        old_type_left = await _type_exists(connection, "email_purpose_old")
    assert purposes == ["email_confirm", "password_reset", "already_registered"]
    assert left_purposes == ["password_reset"]
    assert not old_type_left


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_keeps_one_pending_letter_per_purpose() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_GOOGLE_LINKED)
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "twice@example.com")
        await _new_job(connection, user_id)

    with pytest.raises(IntegrityError):
        async with get_engine().begin() as connection:
            await _new_job(connection, user_id)


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_refuses_while_google_linked_letters_are_pending() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "waiting-link@example.com")
        await _new_job(connection, user_id, "google_linked")

    with pytest.raises(RuntimeError, match="1 google_linked emails are still pending"):
        await _migrate(command.downgrade, REVISION_BEFORE_GOOGLE_LINKED)

    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_engine().connect() as connection:
        version = await connection.scalar(text("SELECT version_num FROM alembic_version"))
        purposes = await _purposes(connection)
        jobs = await _job_count(connection)
    assert version == ScriptDirectory.from_config(_config()).get_current_head()
    assert "google_linked" in purposes
    assert jobs == 1


async def _workspaces_columns(connection: AsyncConnection) -> dict[str, str]:
    rows = await connection.execute(
        text(
            "SELECT column_name, is_nullable FROM information_schema.columns"
            " WHERE table_name = 'workspaces'"
        )
    )
    return {row.column_name: row.is_nullable for row in rows}


async def _membership_indexes(connection: AsyncConnection) -> dict[str, str]:
    rows = await connection.execute(
        text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'memberships'")
    )
    return {row.indexname: row.indexdef for row in rows}


async def _owner_of(connection: AsyncConnection, workspace_id: uuid.UUID) -> Any:
    return await connection.scalar(
        text("SELECT owner_id FROM workspaces WHERE id = :id"), {"id": workspace_id}
    )


async def test_workspace_owner_lives_only_in_memberships() -> None:
    async with get_engine().connect() as connection:
        columns = await _workspaces_columns(connection)

    assert "owner_id" not in columns


async def test_owner_index_is_unique_and_partial() -> None:
    async with get_engine().connect() as connection:
        definitions = await _membership_indexes(connection)

    assert set(definitions) == {
        "memberships_pkey",
        "memberships_workspace_id_idx",
        "memberships_workspace_id_owner_key",
    }
    owner_index = definitions["memberships_workspace_id_owner_key"]
    assert "CREATE UNIQUE INDEX" in owner_index
    assert "(workspace_id)" in owner_index
    assert owner_index.endswith("WHERE (role = 'owner'::workspace_role)")


async def test_workspace_has_at_most_one_owner() -> None:
    async with get_engine().begin() as connection:
        workspace_id = await _new_workspace(connection)
        first = await _new_user(connection, "first-owner@example.com")
        second = await _new_user(connection, "second-owner@example.com")
        await _join(connection, first, workspace_id, role="owner")

        with pytest.raises(IntegrityError, match="memberships_workspace_id_owner_key"):
            await _join(connection, second, workspace_id, role="owner")


async def test_owner_shares_the_workspace_with_members() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        workspace_id = await _new_workspace(connection)
        for index, role in enumerate(("owner", "member", "member")):
            user_id = await _new_user(connection, f"together-{index}@example.com")
            await _join(connection, user_id, workspace_id, role=role)

        count = await connection.scalar(
            text("SELECT count(*) FROM memberships WHERE workspace_id = :id"), {"id": workspace_id}
        )
        assert count == 3
        await session.rollback()


async def test_owners_of_different_workspaces_coexist() -> None:
    factory = get_session_factory()
    async with factory() as session:
        connection = await session.connection()
        for index in range(2):
            user_id = await _new_user(connection, f"own-{index}@example.com")
            await _join(connection, user_id, await _new_workspace(connection), role="owner")

        owners = await connection.scalar(
            text("SELECT count(*) FROM memberships WHERE role = 'owner'")
        )
        assert owners == 2
        await session.rollback()


@pytest.mark.usefixtures("_restores_head")
async def test_upgrade_keeps_workspaces_and_owner_memberships() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_OWNER_ROLE)
    async with get_engine().begin() as connection:
        owner_id = await _new_user(connection, "kept-owner@example.com")
        workspace_id = await _new_workspace_before_owner_role(connection, owner_id)
        await _join(connection, owner_id, workspace_id, role="owner")

    await _migrate(command.upgrade, "head")

    async with get_engine().connect() as connection:
        columns = await _workspaces_columns(connection)
        role = await connection.scalar(
            text("SELECT role::text FROM memberships WHERE user_id = :id"), {"id": owner_id}
        )
        kept = await connection.scalar(
            text("SELECT count(*) FROM workspaces WHERE id = :id"), {"id": workspace_id}
        )
    assert "owner_id" not in columns
    assert role == "owner"
    assert kept == 1


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_restores_owner_from_roles() -> None:
    async with get_engine().begin() as connection:
        first_owner = await _new_user(connection, "restored-1@example.com")
        second_owner = await _new_user(connection, "restored-2@example.com")
        member = await _new_user(connection, "restored-member@example.com")
        first = await _new_workspace(connection)
        second = await _new_workspace(connection)
        await _join(connection, member, first, role="member")
        await _join(connection, first_owner, first, role="owner")
        await _join(connection, second_owner, second, role="owner")

    await _migrate(command.downgrade, REVISION_BEFORE_OWNER_ROLE)

    async with get_engine().connect() as connection:
        owners = {
            first: await _owner_of(connection, first),
            second: await _owner_of(connection, second),
        }
        columns = await _workspaces_columns(connection)
        indexes = await _membership_indexes(connection)
        on_delete = await connection.scalar(
            text(
                "SELECT confdeltype::text FROM pg_constraint"
                " WHERE conname = 'workspaces_owner_id_fkey'"
            )
        )
    assert owners == {first: first_owner, second: second_owner}
    assert columns["owner_id"] == "NO"
    assert on_delete == "r"
    assert "memberships_workspace_id_owner_key" not in indexes


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_refuses_workspace_without_owner() -> None:
    async with get_engine().begin() as connection:
        member = await _new_user(connection, "ownerless@example.com")
        await _join(connection, member, await _new_workspace(connection), role="member")
        await _new_workspace(connection)

    with pytest.raises(RuntimeError, match="2 workspaces have no owner membership"):
        await _migrate(command.downgrade, REVISION_BEFORE_OWNER_ROLE)

    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_engine().connect() as connection:
        version = await connection.scalar(text("SELECT version_num FROM alembic_version"))
        columns = await _workspaces_columns(connection)
        indexes = await _membership_indexes(connection)
    assert version == ScriptDirectory.from_config(_config()).get_current_head()
    assert "owner_id" not in columns
    assert "memberships_workspace_id_owner_key" in indexes


async def _invites_columns(connection: AsyncConnection) -> dict[str, tuple[str, str]]:
    rows = await connection.execute(
        text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns"
            " WHERE table_name = 'invites'"
        )
    )
    return {row.column_name: (row.data_type, row.is_nullable) for row in rows}


INSERT_INVITE = (
    "INSERT INTO invites (id, workspace_id, token_hash, expires_at)"
    " VALUES (:id, :workspace, :hash, :expires)"
)
INSERT_INVITE_WITH_EMAIL = (
    "INSERT INTO invites (id, workspace_id, token_hash, expires_at, email)"
    " VALUES (:id, :workspace, :hash, :expires, :email)"
)


async def _new_invite(
    connection: AsyncConnection, workspace_id: uuid.UUID, **email: str | None
) -> uuid.UUID:
    identifier = uuid.uuid7()
    await connection.execute(
        text(INSERT_INVITE_WITH_EMAIL if email else INSERT_INVITE),
        {
            "id": identifier,
            "workspace": workspace_id,
            "hash": identifier.bytes * 2,
            "expires": datetime.now(UTC) + timedelta(days=7),
            **email,
        },
    )
    return identifier


async def test_invite_is_no_longer_addressed_to_an_email() -> None:
    async with get_engine().connect() as connection:
        columns = await _invites_columns(connection)

    assert set(columns) == {
        "id",
        "workspace_id",
        "token_hash",
        "created_by",
        "expires_at",
        "used_at",
        "used_by",
        "revoked_at",
        "created_at",
        "updated_at",
    }


@pytest.mark.usefixtures("_restores_head")
async def test_upgrade_drops_the_email_and_keeps_invites() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_INVITE_EMAIL_DROP)
    async with get_engine().begin() as connection:
        workspace_id = await _new_workspace(connection)
        invite_id = await _new_invite(connection, workspace_id, email=None)

    await _migrate(command.upgrade, "head")

    async with get_engine().connect() as connection:
        columns = await _invites_columns(connection)
        kept = await connection.scalar(
            text("SELECT workspace_id FROM invites WHERE id = :id"), {"id": invite_id}
        )
    assert "email" not in columns
    assert kept == workspace_id


@pytest.mark.usefixtures("_restores_head")
async def test_upgrade_refuses_while_invites_have_emails() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_INVITE_EMAIL_DROP)
    async with get_engine().begin() as connection:
        workspace_id = await _new_workspace(connection)
        addressed = await _new_invite(connection, workspace_id, email="guest@example.com")
        await _new_invite(connection, workspace_id, email=None)

    with pytest.raises(RuntimeError, match="1 invites have emails"):
        await _migrate(command.upgrade, "head")

    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_engine().connect() as connection:
        version = await connection.scalar(text("SELECT version_num FROM alembic_version"))
        columns = await _invites_columns(connection)
        email = await connection.scalar(
            text("SELECT email FROM invites WHERE id = :id"), {"id": addressed}
        )
    assert version == REVISION_BEFORE_INVITE_EMAIL_DROP
    assert "email" in columns
    assert email == "guest@example.com"


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_restores_an_optional_email_and_keeps_invites() -> None:
    async with get_engine().begin() as connection:
        invite_id = await _new_invite(connection, await _new_workspace(connection))

    await _migrate(command.downgrade, REVISION_BEFORE_INVITE_EMAIL_DROP)

    async with get_engine().connect() as connection:
        columns = await _invites_columns(connection)
        email = await connection.execute(
            text("SELECT email FROM invites WHERE id = :id"), {"id": invite_id}
        )
    assert columns["email"] == ("character varying", "YES")
    assert email.scalar_one() is None


async def test_every_foreign_key_to_workspaces_cascades() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT conrelid::regclass::text, conname, confdeltype::text FROM pg_constraint"
                " WHERE contype = 'f' AND confrelid = 'workspaces'::regclass"
            )
        )
        keys = [tuple(row) for row in rows]

    assert {"memberships", "invites"} <= {table for table, _, _ in keys}
    assert [key for key in keys if key[2] != "c"] == []


async def test_idempotency_key_is_unique_per_user_and_found_by_expiry() -> None:
    async with get_engine().connect() as connection:
        key = await connection.scalar(
            text(
                "SELECT array_agg(a.attname::text ORDER BY k.ord) FROM pg_constraint c"
                " CROSS JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord)"
                " JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum"
                " WHERE c.conrelid = 'idempotency_keys'::regclass AND c.contype = 'p'"
            )
        )
        cascade = await connection.scalar(
            text(
                "SELECT confdeltype::text FROM pg_constraint WHERE contype = 'f'"
                " AND conrelid = 'idempotency_keys'::regclass AND confrelid = 'users'::regclass"
            )
        )
        indexed = await connection.scalar(
            text(
                "SELECT count(*) FROM pg_indexes WHERE tablename = 'idempotency_keys'"
                " AND indexdef LIKE '%(expires_at)'"
            )
        )

    assert key == ["user_id", "key"]
    assert cascade == "c"
    assert indexed == 1


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_drops_idempotency_keys_and_keeps_users() -> None:
    async with get_engine().begin() as connection:
        user_id = await _new_user(connection, "keeper@example.com")
        await connection.execute(
            text(
                "INSERT INTO idempotency_keys (user_id, key, fingerprint, expires_at)"
                " VALUES (:user, 'key-1', :fingerprint, now() + interval '1 day')"
            ),
            {"user": user_id, "fingerprint": b"f" * 32},
        )

    await _migrate(command.downgrade, REVISION_BEFORE_IDEMPOTENCY_KEYS)

    async with get_engine().connect() as connection:
        tables = await _tables(connection)
        kept = await connection.scalar(
            text("SELECT email FROM users WHERE id = :id"), {"id": user_id}
        )
    assert "idempotency_keys" not in tables
    assert kept == "keeper@example.com"


async def _new_ingredient(
    connection: AsyncConnection,
    name: str,
    workspace_id: uuid.UUID | None = None,
    category_id: uuid.UUID | None = None,
    created_by: uuid.UUID | None = None,
) -> uuid.UUID:
    identifier = uuid.uuid7()
    await connection.execute(
        text(
            "INSERT INTO ingredients"
            " (id, name, search_name, workspace_id, category_id, created_by)"
            " VALUES (:id, :name, :name, :workspace, :category, :author)"
        ),
        {
            "id": identifier,
            "name": name,
            "workspace": workspace_id,
            "category": category_id,
            "author": created_by,
        },
    )
    return identifier


async def _new_alias(connection: AsyncConnection, ingredient_id: uuid.UUID, alias: str) -> None:
    await connection.execute(
        text(
            "INSERT INTO ingredient_aliases (ingredient_id, alias, search_alias)"
            " VALUES (:ingredient, :alias, :alias)"
        ),
        {"ingredient": ingredient_id, "alias": alias},
    )


def _ordered(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: json.dumps(row, sort_keys=True))


def _expected_seed() -> dict[str, list[dict[str, Any]]]:
    snapshot = json.loads(SEED_SNAPSHOT.read_text(encoding="utf-8"))
    return {kind: _ordered(rows) for kind, rows in snapshot.items()}


async def _stored_seed(connection: AsyncConnection) -> dict[str, list[dict[str, Any]]]:
    queries = {
        "categories": "SELECT id::text, name, parent_id::text, position FROM ingredient_categories",
        "ingredients": (
            "SELECT id::text, name, search_name, category_id::text, default_unit::text"
            " FROM ingredients WHERE workspace_id IS NULL"
        ),
        "aliases": "SELECT ingredient_id::text, alias, search_alias FROM ingredient_aliases",
    }
    stored = {}
    for kind, query in queries.items():
        rows = await connection.execute(text(query))
        stored[kind] = _ordered([dict(row) for row in rows.mappings()])
    return stored


async def _revision(connection: AsyncConnection) -> str:
    return str(await connection.scalar(text("SELECT version_num FROM alembic_version")))


async def test_unit_stores_values_in_the_agreed_order() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(text("SELECT unnest(enum_range(NULL::unit))::text"))

    assert [row[0] for row in rows] == [
        "g",
        "kg",
        "ml",
        "l",
        "tsp",
        "tbsp",
        "piece",
        "pinch",
        "to_taste",
    ]


async def test_ingredient_search_keys_do_not_depend_on_the_database_collation() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT table_name || '.' || column_name, collation_name"
                " FROM information_schema.columns"
                " WHERE table_name IN ('ingredients', 'ingredient_aliases')"
                " AND column_name IN ('search_name', 'search_alias')"
            )
        )
        collations = {row[0]: row[1] for row in rows}

    assert collations == {
        "ingredients.search_name": "C",
        "ingredient_aliases.search_alias": "C",
    }


async def test_catalog_foreign_keys_have_agreed_delete_rules() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT conname, confdeltype::text FROM pg_constraint WHERE contype = 'f'"
                " AND conrelid IN ('ingredient_categories'::regclass, 'ingredients'::regclass,"
                " 'ingredient_aliases'::regclass)"
            )
        )
        rules = {row[0]: row[1] for row in rows}

    assert rules == {
        "ingredient_categories_parent_id_fkey": "r",
        "ingredients_category_id_fkey": "r",
        "ingredients_workspace_id_fkey": "c",
        "ingredients_created_by_fkey": "n",
        "ingredient_aliases_ingredient_id_fkey": "c",
    }


async def test_global_ingredient_name_is_unique() -> None:
    async with get_engine().connect() as connection:
        await _new_ingredient(connection, "репа")

        with pytest.raises(IntegrityError, match="ingredients_global_search_name_key"):
            await _new_ingredient(connection, "репа")


async def test_local_ingredient_name_is_unique_within_its_workspace() -> None:
    async with get_engine().connect() as connection:
        workspace_id = await _new_workspace(connection)
        await _new_ingredient(connection, "кимчи", workspace_id)

        with pytest.raises(IntegrityError, match="ingredients_local_search_name_key"):
            await _new_ingredient(connection, "кимчи", workspace_id)


async def test_workspaces_may_have_local_ingredients_with_one_name() -> None:
    async with get_engine().connect() as connection:
        first = await _new_workspace(connection)
        second = await _new_workspace(connection)
        await _new_ingredient(connection, "кимчи", first)
        await _new_ingredient(connection, "кимчи", second)

        count = await connection.scalar(
            text("SELECT count(*) FROM ingredients WHERE search_name = 'кимчи'")
        )

    assert count == 2


async def test_alias_leads_to_one_ingredient() -> None:
    async with get_engine().connect() as connection:
        first = await _new_ingredient(connection, "репа")
        second = await _new_ingredient(connection, "брюква")
        await _new_alias(connection, first, "корнеплод")

        with pytest.raises(IntegrityError, match="ingredient_aliases_search_alias_key"):
            await _new_alias(connection, second, "корнеплод")


async def test_deleting_workspace_removes_its_ingredients_and_keeps_the_seed() -> None:
    async with get_engine().connect() as connection:
        workspace_id = await _new_workspace(connection)
        await _new_ingredient(connection, "кимчи", workspace_id)

        await connection.execute(
            text("DELETE FROM workspaces WHERE id = :id"), {"id": workspace_id}
        )

        local = await connection.scalar(
            text("SELECT count(*) FROM ingredients WHERE workspace_id IS NOT NULL")
        )
        stored = await _stored_seed(connection)

    assert local == 0
    assert stored == _expected_seed()


async def test_deleting_author_keeps_the_ingredient() -> None:
    async with get_engine().connect() as connection:
        user_id = await _new_user(connection, "author@example.com")
        workspace_id = await _new_workspace(connection)
        ingredient_id = await _new_ingredient(connection, "кимчи", workspace_id, created_by=user_id)

        await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})

        rows = await connection.execute(
            text("SELECT name, created_by FROM ingredients WHERE id = :id"), {"id": ingredient_id}
        )
        left = [tuple(row) for row in rows]

    assert left == [("кимчи", None)]


async def test_database_has_exactly_the_seed_of_the_snapshot() -> None:
    async with get_engine().connect() as connection:
        stored = await _stored_seed(connection)

    assert stored == _expected_seed()


@pytest.mark.usefixtures("_restores_head")
async def test_repeated_seed_repairs_damaged_rows_without_duplicates() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_RECIPES)
    async with get_engine().begin() as connection:
        for statement in (
            "UPDATE ingredients SET name = 'X', default_unit = NULL, category_id = NULL,"
            " updated_at = '2026-01-01T00:00:00Z' WHERE search_name = 'картофель'",
            "DELETE FROM ingredients WHERE search_name = 'морковь'",
            "UPDATE ingredient_categories SET name = 'Y', position = 99 WHERE name = 'Грибы'",
            "UPDATE ingredient_aliases SET alias = 'Z' WHERE search_alias = 'картошка'",
        ):
            changed = await connection.execute(text(statement))
            assert changed.rowcount == 1
    await _migrate(command.stamp, REVISION_BEFORE_SEED)

    await _migrate(command.upgrade, "head")

    async with get_engine().connect() as connection:
        stored = await _stored_seed(connection)
        repaired_now = await connection.scalar(
            text(
                "SELECT updated_at > now() - interval '1 hour' FROM ingredients"
                " WHERE search_name = 'картофель'"
            )
        )
    assert stored == _expected_seed()
    assert repaired_now is True


@pytest.mark.usefixtures("_restores_head")
async def test_seed_downgrade_removes_only_the_seed() -> None:
    category_id = uuid.uuid7()
    async with get_engine().begin() as connection:
        await connection.execute(
            text("INSERT INTO ingredient_categories (id, name) VALUES (:id, 'Позже')"),
            {"id": category_id},
        )
        await _new_ingredient(connection, "репа", category_id=category_id)

    await _migrate(command.downgrade, REVISION_BEFORE_SEED)

    async with get_engine().begin() as connection:
        stored = await _stored_seed(connection)
        await connection.execute(text("DELETE FROM ingredients"))
        await connection.execute(text("DELETE FROM ingredient_categories"))
    assert [row["name"] for row in stored["ingredients"]] == ["репа"]
    assert [row["name"] for row in stored["categories"]] == ["Позже"]
    assert stored["aliases"] == []


@pytest.mark.usefixtures("_restores_head")
async def test_seed_downgrade_refuses_while_local_ingredients_exist() -> None:
    async with get_engine().begin() as connection:
        workspace_id = await _new_workspace(connection)
        category_id = await connection.scalar(
            text("SELECT id FROM ingredient_categories WHERE name = 'Соусы'")
        )
        await _new_ingredient(connection, "кимчи", workspace_id, category_id)

    with pytest.raises(RuntimeError, match="Cannot downgrade: 1 local ingredients still exist"):
        await _migrate(command.downgrade, REVISION_BEFORE_SEED)

    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_engine().connect() as connection:
        revision = await _revision(connection)
        stored = await _stored_seed(connection)
        local = await connection.scalar(
            text("SELECT name FROM ingredients WHERE workspace_id IS NOT NULL")
        )
    assert revision == ScriptDirectory.from_config(_config()).get_current_head()
    assert stored == _expected_seed()
    assert local == "кимчи"


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_before_catalog_removes_tables_and_the_unit_type() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_CATALOG)

    async with get_engine().connect() as connection:
        tables = await _tables(connection)
        unit_left = await _type_exists(connection, "unit")
    assert not {"ingredient_categories", "ingredients", "ingredient_aliases"} & tables
    assert not unit_left


@pytest.mark.usefixtures("_restores_head")
async def test_catalog_downgrade_refuses_only_while_local_ingredients_exist() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_SEED)
    async with get_engine().begin() as connection:
        workspace_id = await _new_workspace(connection)
        await _new_ingredient(connection, "кимчи", workspace_id)
        await _new_ingredient(connection, "репа")

    with pytest.raises(RuntimeError, match="Cannot downgrade: 1 local"):
        await _migrate(command.downgrade, REVISION_BEFORE_CATALOG)

    get_engine.cache_clear()
    get_session_factory.cache_clear()
    async with get_engine().begin() as connection:
        revision = await _revision(connection)
        names = await connection.execute(text("SELECT name FROM ingredients ORDER BY name"))
        kept = {row[0] for row in names}
        await connection.execute(text("DELETE FROM ingredients"))
    assert revision == REVISION_BEFORE_SEED
    assert kept == {"кимчи", "репа"}


def test_migrations_do_not_import_the_application() -> None:
    importing = sorted(
        path.name
        for path in (ALEMBIC_DIR / "versions").glob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if (isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "app")
        or (
            isinstance(node, ast.Import)
            and any(alias.name.split(".")[0] == "app" for alias in node.names)
        )
    )

    assert importing == []


async def _new_recipe(
    connection: AsyncConnection, workspace_id: uuid.UUID, ingredient_id: uuid.UUID | None = None
) -> uuid.UUID:
    identifier = uuid.uuid7()
    await connection.execute(
        text(
            "INSERT INTO recipes (id, workspace_id, title, search_title, instructions)"
            " VALUES (:id, :workspace, 'Рамен', ' рамен', '')"
        ),
        {"id": identifier, "workspace": workspace_id},
    )
    if ingredient_id is not None:
        await connection.execute(
            text(
                "INSERT INTO recipe_ingredients (recipe_id, position, ingredient_id, amount, unit)"
                " VALUES (:recipe, 0, :ingredient, 0.1, 'kg')"
            ),
            {"recipe": identifier, "ingredient": ingredient_id},
        )
    return identifier


async def test_recipe_columns_have_agreed_types_and_nullability() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT table_name, column_name, udt_name, is_nullable,"
                " numeric_precision, numeric_scale FROM information_schema.columns"
                " WHERE table_name IN ('recipes', 'recipe_ingredients')"
            )
        )
        columns = {f"{row[0]}.{row[1]}": tuple(row[2:]) for row in rows}

    assert columns == {
        "recipes.id": ("uuid", "NO", None, None),
        "recipes.workspace_id": ("uuid", "NO", None, None),
        "recipes.title": ("varchar", "NO", None, None),
        "recipes.search_title": ("varchar", "NO", None, None),
        "recipes.instructions": ("varchar", "NO", None, None),
        "recipes.active_time_minutes": ("int2", "YES", 16, 0),
        "recipes.image_id": ("uuid", "YES", None, None),
        "recipes.created_by": ("uuid", "YES", None, None),
        "recipes.created_at": ("timestamptz", "NO", None, None),
        "recipes.updated_at": ("timestamptz", "NO", None, None),
        "recipe_ingredients.recipe_id": ("uuid", "NO", None, None),
        "recipe_ingredients.position": ("int2", "NO", 16, 0),
        "recipe_ingredients.ingredient_id": ("uuid", "NO", None, None),
        "recipe_ingredients.amount": ("numeric", "YES", 10, 3),
        "recipe_ingredients.unit": ("unit", "NO", None, None),
        "recipe_ingredients.note": ("varchar", "YES", None, None),
    }


async def test_recipe_foreign_keys_have_agreed_rules() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT conname, confdeltype::text, condeferrable, condeferred FROM pg_constraint"
                " WHERE contype = 'f'"
                " AND conrelid IN ('recipes'::regclass, 'recipe_ingredients'::regclass)"
            )
        )
        rules = {row[0]: tuple(row[1:]) for row in rows}

    assert rules == {
        "recipes_workspace_id_fkey": ("c", False, False),
        "recipes_created_by_fkey": ("n", False, False),
        "recipes_image_id_fkey": ("a", False, False),
        "recipe_ingredients_recipe_id_fkey": ("c", False, False),
        "recipe_ingredients_ingredient_id_fkey": ("a", True, True),
    }


async def test_workspace_with_a_recipe_on_its_own_ingredient_can_be_deleted() -> None:
    async with get_engine().begin() as connection:
        workspace_id = await _new_workspace(connection)
        kimchi = await _new_ingredient(connection, "кимчи", workspace_id)
        await _new_recipe(connection, workspace_id, kimchi)

    async with get_engine().begin() as connection:
        await connection.execute(
            text("DELETE FROM workspaces WHERE id = :id"), {"id": workspace_id}
        )

    async with get_engine().connect() as connection:
        left = await connection.scalar(
            text(
                "SELECT (SELECT count(*) FROM recipes) + (SELECT count(*) FROM recipe_ingredients)"
                " + (SELECT count(*) FROM ingredients WHERE workspace_id IS NOT NULL)"
            )
        )
    assert left == 0


async def test_ingredient_in_a_recipe_cannot_be_deleted_by_commit_time() -> None:
    async with get_engine().begin() as connection:
        workspace_id = await _new_workspace(connection)
        kimchi = await _new_ingredient(connection, "кимчи", workspace_id)
        await _new_recipe(connection, workspace_id, kimchi)

    async with get_engine().connect() as connection:
        transaction = await connection.begin()
        deleted = await connection.execute(
            text("DELETE FROM ingredients WHERE id = :id"), {"id": kimchi}
        )
        assert deleted.rowcount == 1
        with pytest.raises(IntegrityError, match="recipe_ingredients_ingredient_id_fkey"):
            await transaction.commit()

    async with get_engine().begin() as connection:
        kept = await connection.scalar(
            text("SELECT count(*) FROM ingredients WHERE id = :id"), {"id": kimchi}
        )
        await connection.execute(
            text("DELETE FROM workspaces WHERE id = :id"), {"id": workspace_id}
        )
    assert kept == 1


@pytest.mark.usefixtures("_restores_head")
async def test_recipes_downgrade_refuses_while_recipes_exist() -> None:
    async with get_engine().begin() as connection:
        await _new_recipe(connection, await _new_workspace(connection))

    with pytest.raises(RuntimeError, match="Cannot downgrade: 1 recipes"):
        await _migrate(command.downgrade, REVISION_BEFORE_RECIPES)

    async with get_engine().connect() as connection:
        assert {"recipes", "recipe_ingredients"} <= await _tables(connection)


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_before_recipes_keeps_the_shared_unit_type() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_RECIPES)

    async with get_engine().connect() as connection:
        tables = await _tables(connection)
        unit_left = await _type_exists(connection, "unit")
    assert not {"recipes", "recipe_ingredients"} & tables
    assert {"ingredients", "ingredient_aliases"} <= tables
    assert unit_left


async def _new_tag(
    connection: AsyncConnection,
    name: str,
    workspace_id: uuid.UUID,
    recipe_id: uuid.UUID | None = None,
) -> uuid.UUID:
    identifier = uuid.uuid7()
    await connection.execute(
        text(
            "INSERT INTO tags (id, name, search_name, workspace_id)"
            " VALUES (:id, :name, :name, :workspace)"
        ),
        {"id": identifier, "name": name, "workspace": workspace_id},
    )
    if recipe_id is not None:
        await connection.execute(
            text("INSERT INTO recipe_tags (recipe_id, tag_id) VALUES (:recipe, :tag)"),
            {"recipe": recipe_id, "tag": identifier},
        )
    return identifier


async def test_tag_columns_have_agreed_types_nullability_and_collation() -> None:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT table_name, column_name, udt_name, is_nullable, collation_name"
                " FROM information_schema.columns WHERE table_name IN ('tags', 'recipe_tags')"
            )
        )
        columns = {f"{row[0]}.{row[1]}": tuple(row[2:]) for row in rows}

    assert columns == {
        "tags.id": ("uuid", "NO", None),
        "tags.workspace_id": ("uuid", "NO", None),
        "tags.name": ("varchar", "NO", None),
        "tags.search_name": ("varchar", "NO", "C"),
        "tags.created_by": ("uuid", "YES", None),
        "tags.created_at": ("timestamptz", "NO", None),
        "tags.updated_at": ("timestamptz", "NO", None),
        "recipe_tags.recipe_id": ("uuid", "NO", None),
        "recipe_tags.tag_id": ("uuid", "NO", None),
    }


async def test_tag_foreign_keys_and_indexes_are_as_agreed() -> None:
    async with get_engine().connect() as connection:
        keys = await connection.execute(
            text(
                "SELECT conname, confdeltype::text, condeferrable FROM pg_constraint"
                " WHERE contype = 'f' AND conrelid IN ('tags'::regclass, 'recipe_tags'::regclass)"
            )
        )
        rules = {row[0]: tuple(row[1:]) for row in keys}
        rows = await connection.execute(
            text(
                "SELECT indexname, substring(indexdef FROM '[(].*$') FROM pg_indexes"
                " WHERE tablename IN ('tags', 'recipe_tags')"
            )
        )
        indexes = {row[0]: row[1] for row in rows}

    assert rules == {
        "tags_workspace_id_fkey": ("c", False),
        "tags_created_by_fkey": ("n", False),
        "recipe_tags_recipe_id_fkey": ("c", False),
        "recipe_tags_tag_id_fkey": ("c", False),
    }
    assert indexes == {
        "tags_pkey": "(id)",
        "tags_created_by_idx": "(created_by)",
        "tags_workspace_id_search_name_key": "(workspace_id, search_name)",
        "recipe_tags_pkey": "(recipe_id, tag_id)",
        "recipe_tags_tag_id_idx": "(tag_id)",
    }


async def test_tag_name_is_unique_within_its_workspace_only() -> None:
    async with get_engine().connect() as connection:
        workspace_id = await _new_workspace(connection)
        await _new_tag(connection, "завтрак", workspace_id)
        await _new_tag(connection, "завтрак", await _new_workspace(connection))

        with pytest.raises(IntegrityError, match="tags_workspace_id_search_name_key"):
            await _new_tag(connection, "завтрак", workspace_id)


async def test_workspace_with_tagged_recipes_can_be_deleted() -> None:
    async with get_engine().begin() as connection:
        workspace_id = await _new_workspace(connection)
        kimchi = await _new_ingredient(connection, "кимчи", workspace_id)
        recipe_id = await _new_recipe(connection, workspace_id, kimchi)
        await _new_tag(connection, "завтрак", workspace_id, recipe_id)

    async with get_engine().begin() as connection:
        await connection.execute(
            text("DELETE FROM workspaces WHERE id = :id"), {"id": workspace_id}
        )

    async with get_engine().connect() as connection:
        left = await connection.scalar(
            text(
                "SELECT (SELECT count(*) FROM tags) + (SELECT count(*) FROM recipe_tags)"
                " + (SELECT count(*) FROM recipes)"
            )
        )
    assert left == 0


@pytest.mark.usefixtures("_restores_head")
async def test_tags_downgrade_refuses_even_while_no_recipe_has_them() -> None:
    async with get_engine().begin() as connection:
        await _new_tag(connection, "завтрак", await _new_workspace(connection))

    with pytest.raises(RuntimeError, match="Cannot downgrade: 1 tags"):
        await _migrate(command.downgrade, REVISION_BEFORE_TAGS)

    async with get_engine().connect() as connection:
        assert {"tags", "recipe_tags"} <= await _tables(connection)


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_before_tags_keeps_the_recipes() -> None:
    async with get_engine().begin() as connection:
        await _new_recipe(connection, await _new_workspace(connection))

    await _migrate(command.downgrade, REVISION_BEFORE_TAGS)

    async with get_engine().connect() as connection:
        tables = await _tables(connection)
        kept = await connection.scalar(text("SELECT count(*) FROM recipes"))
    assert not {"tags", "recipe_tags"} & tables
    assert kept == 1


async def _recipe_indexes() -> dict[str, str]:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'recipes'")
        )
        return {row[0]: row[1].partition(" USING ")[2] for row in rows}


async def _title_collation() -> str | None:
    async with get_engine().connect() as connection:
        collation: str | None = await connection.scalar(
            text(
                "SELECT collation_name FROM information_schema.columns"
                " WHERE table_name = 'recipes' AND column_name = 'title'"
            )
        )
    return collation


async def test_every_recipe_sort_has_its_index_and_titles_a_russian_collation() -> None:
    assert await _recipe_indexes() == {
        "recipes_pkey": "btree (id)",
        "recipes_created_by_idx": "btree (created_by)",
        "recipes_image_id_idx": "btree (image_id)",
        "recipes_workspace_id_created_at_id_idx": "btree (workspace_id, created_at, id)",
        "recipes_workspace_id_title_id_idx": "btree (workspace_id, title, id)",
        "recipes_workspace_id_time_key_id_idx": (
            "btree (workspace_id, COALESCE((active_time_minutes)::integer, 32767), id)"
        ),
    }
    assert await _title_collation() == "ru-x-icu"


@pytest.mark.usefixtures("_restores_head")
async def test_recipe_indexes_go_down_and_up_with_recipes_in_place() -> None:
    async with get_engine().begin() as connection:
        await _new_recipe(connection, await _new_workspace(connection))

    await _migrate(command.downgrade, REVISION_BEFORE_RECIPE_INDEXES)
    before = await _recipe_indexes()
    collation_before = await _title_collation()
    await _migrate(command.upgrade, "head")

    assert before == {
        "recipes_pkey": "btree (id)",
        "recipes_created_by_idx": "btree (created_by)",
        "recipes_workspace_id_idx": "btree (workspace_id)",
    }
    assert collation_before is None
    assert await _title_collation() == "ru-x-icu"
    async with get_engine().connect() as connection:
        assert await connection.scalar(text("SELECT count(*) FROM recipes")) == 1


async def test_search_title_has_no_default_and_a_byte_order_collation() -> None:
    async with get_engine().connect() as connection:
        column = await connection.execute(
            text(
                "SELECT collation_name, column_default FROM information_schema.columns"
                " WHERE table_name = 'recipes' AND column_name = 'search_title'"
            )
        )

    assert tuple(column.one()) == ("C", None)


@pytest.mark.usefixtures("_restores_head")
async def test_search_titles_of_old_recipes_are_the_ones_the_application_makes() -> None:
    titles = [
        "Салат «Оливье»",
        "Ёжики по-домашнему",
        "Е\u0308жики",
        "Пирог №1 ½",
        "snake_case 100%",
        "🍲",
        "Straße  ＡＢＣ",
    ]
    await _migrate(command.downgrade, REVISION_BEFORE_SEARCH_TITLE)
    async with get_engine().begin() as connection:
        workspace_id = await _new_workspace(connection)
        await connection.execute(
            text(
                "INSERT INTO recipes (id, workspace_id, title, instructions, updated_at)"
                " VALUES (:id, :workspace, :title, '', '2026-01-01T00:00:00Z')"
            ),
            [{"id": uuid.uuid7(), "workspace": workspace_id, "title": title} for title in titles],
        )

    await _migrate(command.upgrade, "head")

    async with get_engine().connect() as connection:
        rows = (
            await connection.execute(text("SELECT title, search_title, updated_at FROM recipes"))
        ).all()
    assert {row.title: row.search_title for row in rows} == {
        title: title_key(title) for title in titles
    }
    assert {row.updated_at for row in rows} == {datetime(2026, 1, 1, tzinfo=UTC)}


@pytest.mark.usefixtures("_restores_head")
async def test_downgrade_before_search_title_keeps_the_recipes() -> None:
    async with get_engine().begin() as connection:
        await _new_recipe(connection, await _new_workspace(connection))

    await _migrate(command.downgrade, REVISION_BEFORE_SEARCH_TITLE)

    async with get_engine().connect() as connection:
        columns = await connection.execute(
            text("SELECT column_name FROM information_schema.columns WHERE table_name = 'recipes'")
        )
        assert "search_title" not in set(columns.scalars())
        assert await connection.scalar(text("SELECT title FROM recipes")) == "Рамен"


async def _new_image(
    connection: AsyncConnection, workspace_id: uuid.UUID, status: str = "awaiting_upload"
) -> uuid.UUID:
    identifier = uuid.uuid7()
    await connection.execute(
        text(
            "INSERT INTO images (id, workspace_id, status, declared_bytes)"
            " VALUES (:id, :workspace, :status, 1024)"
        ),
        {"id": identifier, "workspace": workspace_id, "status": status},
    )
    return identifier


async def test_image_waits_for_its_file_by_default_and_goes_with_its_workspace() -> None:
    async with get_engine().connect() as connection:
        workspace_id = await _new_workspace(connection)
        author = await _new_user(connection, "photo@example.org")
        await connection.execute(
            text(
                "INSERT INTO images (id, workspace_id, created_by, declared_bytes)"
                " VALUES (:id, :workspace, :author, 1024)"
            ),
            {"id": uuid.uuid7(), "workspace": workspace_id, "author": author},
        )
        await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": author})
        row = (await connection.execute(text("SELECT status, created_by FROM images"))).one()
        await connection.execute(
            text("DELETE FROM workspaces WHERE id = :id"), {"id": workspace_id}
        )
        left = await connection.scalar(text("SELECT count(*) FROM images"))

    assert tuple(row) == ("awaiting_upload", None)
    assert left == 0


@pytest.mark.usefixtures("_restores_head")
async def test_images_downgrade_refuses_while_there_is_one() -> None:
    async with get_engine().begin() as connection:
        await _new_image(connection, await _new_workspace(connection))

    with pytest.raises(RuntimeError, match="Cannot downgrade: 1 images"):
        await _migrate(command.downgrade, REVISION_BEFORE_IMAGES)

    async with get_engine().connect() as connection:
        assert "images" in await _tables(connection)


@pytest.mark.usefixtures("_restores_head")
async def test_images_go_down_with_their_type_and_up_again() -> None:
    await _migrate(command.downgrade, REVISION_BEFORE_IMAGES)
    async with get_engine().connect() as connection:
        assert "images" not in await _tables(connection)
        assert not await _type_exists(connection, "image_status")

    await _migrate(command.upgrade, "head")
    async with get_engine().connect() as connection:
        assert "images" in await _tables(connection)


async def _image_columns() -> set[str]:
    async with get_engine().connect() as connection:
        rows = await connection.execute(
            text("SELECT column_name FROM information_schema.columns WHERE table_name = 'images'")
        )
        return set(rows.scalars())


@pytest.mark.usefixtures("_restores_head")
async def test_queued_image_survives_the_way_down_and_up_and_is_due() -> None:
    async with get_engine().begin() as connection:
        await _new_image(connection, await _new_workspace(connection), "pending")

    await _migrate(command.downgrade, REVISION_BEFORE_IMAGE_PROCESSING)
    before = await _image_columns()
    await _migrate(command.upgrade, "head")

    assert not {"stored_bytes", "attempts", "available_at"} & before
    async with get_engine().connect() as connection:
        due = await connection.execute(
            text("SELECT attempts, available_at <= now(), locked_until FROM images")
        )
        assert tuple(due.one()) == (0, True, None)


@pytest.mark.usefixtures("_restores_head")
async def test_image_processing_downgrade_refuses_while_an_image_is_ready() -> None:
    async with get_engine().begin() as connection:
        await _new_image(connection, await _new_workspace(connection), "ready")

    with pytest.raises(RuntimeError, match="Cannot downgrade: 1 images are ready"):
        await _migrate(command.downgrade, REVISION_BEFORE_IMAGE_PROCESSING)

    assert "stored_bytes" in await _image_columns()


async def _new_recipe_with_image(connection: AsyncConnection) -> tuple[uuid.UUID, uuid.UUID]:
    workspace_id = await _new_workspace(connection)
    image_id = await _new_image(connection, workspace_id, "failed")
    recipe_id = await _new_recipe(connection, workspace_id)
    await connection.execute(
        text("UPDATE recipes SET image_id = :image WHERE id = :recipe"),
        {"image": image_id, "recipe": recipe_id},
    )
    return workspace_id, image_id


async def test_image_of_a_recipe_goes_only_with_the_whole_workspace() -> None:
    async with get_engine().connect() as connection:
        workspace_id, image_id = await _new_recipe_with_image(connection)
        savepoint = await connection.begin_nested()
        with pytest.raises(IntegrityError, match="recipes_image_id_fkey"):
            await connection.execute(text("DELETE FROM images WHERE id = :id"), {"id": image_id})
        await savepoint.rollback()

        await connection.execute(
            text("DELETE FROM workspaces WHERE id = :id"), {"id": workspace_id}
        )

        left = await connection.scalar(
            text("SELECT (SELECT count(*) FROM images) + (SELECT count(*) FROM recipes)")
        )
    assert left == 0


@pytest.mark.usefixtures("_restores_head")
async def test_recipe_image_downgrade_refuses_while_a_recipe_has_one() -> None:
    async with get_engine().begin() as connection:
        await _new_recipe_with_image(connection)

    with pytest.raises(RuntimeError, match="Cannot downgrade: 1 recipes have an image"):
        await _migrate(command.downgrade, REVISION_BEFORE_RECIPE_IMAGE)


@pytest.mark.usefixtures("_restores_head")
async def test_recipe_image_goes_down_and_up_with_recipes_in_place() -> None:
    async with get_engine().begin() as connection:
        await _new_recipe(connection, await _new_workspace(connection))

    await _migrate(command.downgrade, REVISION_BEFORE_RECIPE_IMAGE)
    await _migrate(command.upgrade, "head")

    async with get_engine().connect() as connection:
        row = await connection.execute(text("SELECT title, image_id FROM recipes"))
        assert tuple(row.one()) == ("Рамен", None)
    assert (await _recipe_indexes())["recipes_image_id_idx"] == "btree (image_id)"


async def _note_deletion(connection: AsyncConnection, finished: bool) -> None:
    await connection.execute(
        text(
            "INSERT INTO deleted_workspaces (workspace_id, files_deleted_at)"
            " VALUES (:id, CASE WHEN :finished THEN now() END)"
        ),
        {"id": uuid.uuid7(), "finished": finished},
    )


async def test_deletion_note_needs_no_workspace() -> None:
    async with get_engine().connect() as connection:
        await _note_deletion(connection, finished=False)
        row = await connection.execute(
            text(
                "SELECT deleted_at = now(), files_deleted_at IS NULL,"
                " (SELECT count(*) FROM pg_constraint WHERE contype = 'f'"
                " AND conrelid = 'deleted_workspaces'::regclass) FROM deleted_workspaces"
            )
        )
        assert tuple(row.one()) == (True, True, 0)


@pytest.mark.usefixtures("_restores_head")
async def test_deleted_workspaces_downgrade_refuses_while_files_wait() -> None:
    async with get_engine().begin() as connection:
        await _note_deletion(connection, finished=True)
        await _note_deletion(connection, finished=False)

    with pytest.raises(RuntimeError, match="files of 1 workspaces are not deleted yet"):
        await _migrate(command.downgrade, REVISION_BEFORE_DELETED_WORKSPACES)
    async with get_engine().begin() as connection:
        await connection.execute(text("DELETE FROM deleted_workspaces"))


@pytest.mark.usefixtures("_restores_head")
async def test_deleted_workspaces_go_down_and_up_when_the_files_are_gone() -> None:
    async with get_engine().begin() as connection:
        await _note_deletion(connection, finished=True)

    await _migrate(command.downgrade, REVISION_BEFORE_DELETED_WORKSPACES)
    await _migrate(command.upgrade, "head")

    async with get_engine().connect() as connection:
        assert await connection.scalar(text("SELECT count(*) FROM deleted_workspaces")) == 0
